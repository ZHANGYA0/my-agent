"""Offline bridge checks, including cancellation and real native process teardown."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from my_agent.domain.models import (
    ActionPreview,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    RunState,
    ToolCall,
)
from scripts.run_terminal_bench_agent import (
    TerminalPeer,
    main_async,
    reviewed_terminal_digest,
    run_runtime,
)


@pytest.mark.asyncio
async def test_peer_keeps_full_large_result() -> None:
    large = "x" * 200_000
    reader = io.StringIO(
        json.dumps({"type": "result", "id": 1, "result": {"stdout": large}}) + "\n"
    )
    writer = io.StringIO()
    peer = TerminalPeer(reader, writer)
    task = asyncio.create_task(peer.execute({"command": "printf test"}))
    await asyncio.sleep(0)
    await peer.receive()
    result = await task
    assert result["stdout"] == large
    assert json.loads(writer.getvalue())["request"]["command"] == "printf test"


@pytest.mark.asyncio
async def test_eof_cancels_model_wait_without_hanging(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cancelled = asyncio.Event()

    async def slow(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            await asyncio.Event().wait()
            return {}
        finally:
            cancelled.set()

    monkeypatch.setattr("scripts.run_terminal_bench_agent.run_runtime", slow)
    peer = TerminalPeer(io.StringIO('{"type":"start","instruction":"test"}\n'), io.StringIO())
    args = SimpleNamespace(output=tmp_path, provider="demo", model="demo")
    with pytest.raises(RuntimeError, match="closed"):
        await asyncio.wait_for(main_async(args, peer), 3)
    assert cancelled.is_set()


def test_reviewer_refuses_other_capabilities() -> None:
    state = RunState(
        run_id=uuid4(),
        pending_approval_stage="approval",
        pending_tool_call=ToolCall(call_id="bad", name="run_command", arguments={"command": "id"}),
        pending_action_preview=ActionPreview(
            summary="bad", details={"tool": "run_command"}, action_digest="a" * 64
        ),
    )
    with pytest.raises(RuntimeError, match="Unexpected approval"):
        reviewed_terminal_digest(state)


@pytest.mark.asyncio
async def test_native_runtime_records_offline_run_and_only_remote_tools(tmp_path: Path) -> None:
    peer = TerminalPeer(io.StringIO(), io.StringIO())
    result = await run_runtime(peer, tmp_path, {"instruction": "offline control"}, "demo", "demo")
    assert result["status"] == "completed"
    assert result["usage"]["total_tokens"] == 0
    assert await asyncio.to_thread((tmp_path / "events.db").is_file)
    config = json.loads(
        await asyncio.to_thread((tmp_path / "runtime-config.json").read_text, encoding="utf-8")
    )
    assert {spec["name"] for spec in config["tools"]} == {
        "terminal_exec",
        "terminal_start",
        "terminal_wait",
        "tool_result_read",
        "tool_result_search",
    }
    text = await asyncio.to_thread((tmp_path / "events.jsonl").read_text, encoding="utf-8")
    events = [json.loads(line) for line in text.splitlines()]
    assert events[0]["type"] == "run.started"
    assert events[-1]["type"] == "run.completed"


@pytest.mark.asyncio
async def test_runtime_approves_only_isolated_terminal_and_records_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class ScriptedModel:
        name = "offline-scripted"
        capabilities = ModelProviderCapabilities(tool_calling=True)

        async def generate(self, request: ModelRequest) -> ModelResponse:
            if any(item.kind == "tool_result" for item in request.items):
                return ModelResponse(final_text="Control finished")
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="synthetic-terminal-1",
                        name="terminal_exec",
                        arguments={"command": "printf synthetic-control"},
                    )
                ]
            )

    monkeypatch.setattr(
        "my_agent.composition.bootstrap.build_provider", lambda *args, **kwargs: ScriptedModel()
    )
    peer = TerminalPeer(io.StringIO(), io.StringIO())
    calls: list[dict[str, Any]] = []

    async def remote(request: dict[str, Any]) -> dict[str, Any]:
        calls.append(request)
        return {"stdout": "synthetic-control", "stderr": "", "exit_code": 0}

    monkeypatch.setattr(peer, "execute", remote)
    result = await run_runtime(
        peer, tmp_path, {"instruction": "Synthetic control only"}, "demo", "demo"
    )
    assert result["status"] == "completed"
    assert len(calls) == 1 and calls[0]["command"] == "printf synthetic-control"
    text = await asyncio.to_thread((tmp_path / "events.jsonl").read_text, encoding="utf-8")
    events = [json.loads(line) for line in text.splitlines()]
    kinds = [event["type"] for event in events]
    assert "tool.approval_required" in kinds
    assert "tool.approved" in kinds
    assert "tool.completed" in kinds


@pytest.mark.asyncio
async def test_native_cli_protocol_and_clean_exit(tmp_path: Path) -> None:
    root = await asyncio.to_thread(Path(__file__).resolve)
    script = root.parents[2] / "scripts/run_terminal_bench_agent.py"
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        str(script),
        "--output",
        str(tmp_path / "native"),
        "--provider",
        "demo",
        "--model",
        "demo",
        env={**os.environ, "USERPROFILE": str(tmp_path / "isolated-user")},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert child.stdin is not None and child.stdout is not None
    try:
        child.stdin.write(b'{"type":"start","instruction":"Offline protocol control"}\n')
        await child.stdin.drain()
        ready = json.loads(await asyncio.wait_for(child.stdout.readline(), 25))
        assert ready["type"] == "ready"
        done = json.loads(await asyncio.wait_for(child.stdout.readline(), 25))
        assert done["type"] == "done" and done["result"]["status"] == "completed"
        child.stdin.close()
        _, stderr = await asyncio.wait_for(child.communicate(), 15)
        assert child.returncode == 0, stderr.decode(errors="replace")
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()
