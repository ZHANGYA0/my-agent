"""Host my-agent's normal runtime behind a container-only JSON-lines terminal port.

This process never imports Harbor. Credentials stay in the normal local Settings
mechanism; stdin contains only the public instruction and terminal responses.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any, TextIO, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.models import ApprovalDecision, RiskLevel
from my_agent.tools.managed_terminal import managed_terminal_tools


class TerminalPeer:
    """EOF cancels an active run, including when it is waiting on a model."""

    def __init__(self, reader: TextIO, writer: TextIO) -> None:
        self.reader = reader
        self.writer = writer
        self.pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.sequence = 0

    def emit(self, message: dict[str, Any]) -> None:
        self.writer.write(json.dumps(message, ensure_ascii=True) + "\n")
        self.writer.flush()

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self.sequence += 1
        number = self.sequence
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.pending[number] = future
        self.emit({"type": "exec", "id": number, "request": arguments})
        try:
            return await future
        finally:
            self.pending.pop(number, None)

    async def receive(self) -> None:
        try:
            while line := await asyncio.to_thread(self.reader.readline):
                message = json.loads(line)
                if message.get("type") != "result":
                    raise ValueError("Unexpected terminal response type")
                future = self.pending.get(message["id"])
                if future is not None and not future.done():
                    future.set_result(cast(dict[str, Any], message["result"]))
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.cancel()


def reviewed_terminal_digest(state: Any) -> str:
    """Auto-approval is confined to this adapter's one isolated capability."""
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if not (
        state.pending_approval_stage == "approval"
        and call is not None
        and preview is not None
        and call.name in {"terminal_exec", "terminal_start"}
        and preview.details.get("tool") == call.name
        and preview.details.get("arguments") == call.arguments
        and preview.details.get("risk_level") == RiskLevel.R2_EXTERNAL_OR_COMMAND.value
        and preview.details.get("resource_scopes") == ["terminal:assigned_environment"]
    ):
        raise RuntimeError("Unexpected approval: no host or additional permission granted")
    return cast(str, preview.action_digest)


async def run_runtime(
    peer: TerminalPeer, output: Path, initial: dict[str, Any], provider: str, model: str
) -> dict[str, Any]:
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=True)
    workspace = output / "runtime-workspace"
    settings = Settings(
        provider=cast(Any, provider),
        model=model,
        model_routes=[],
        mcp_servers=[],
        workspace=workspace,
        database_url=f"sqlite+aiosqlite:///{(output / 'events.db').as_posix()}",
        api_capture_directory=output / "api-exchanges",
        max_turns=200,
        max_wall_time_seconds=None,
        terminal_synthesis_enabled=False,
    )
    components = await build_container(
        settings,
        isolated_tools=managed_terminal_tools(peer.execute),
    )
    (output / "runtime-config.json").write_text(
        json.dumps(
            {
                "provider": provider,
                "model": model,
                "model_routes": [],
                "max_turns": 200,
                "wall_clock_owner": "Harbor official task timeout",
                "early_synthesis": False,
                "tools": [spec.model_dump(mode="json") for spec in components.runtime.tool_specs],
                "approvals": (
                    "Bound once-only approval of terminal:assigned_environment; no host tools"
                ),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    run_id = None
    try:
        with (output / "events.jsonl").open("x", encoding="utf-8", buffering=1) as events:

            async def consume(stream: Any) -> None:
                nonlocal run_id
                async for event in stream:
                    run_id = event.run_id
                    events.write(event.model_dump_json() + "\n")

            await consume(
                components.service.stream_start(
                    str(initial["instruction"]),
                    model=settings.resolved_model,
                    instructions=(
                        "Operate only in the assigned task container using terminal_exec. "
                        "Container paths are not host paths. Use commands to inspect, edit, test "
                        "and finish the task. Do not access benchmark reference solutions or "
                        "hidden verifier code, including online copies. Describe what you actually "
                        "completed and tested. All normal run and context rules remain active."
                    ),
                )
            )
            if run_id is None:
                raise RuntimeError("Runtime emitted no events")
            view = await components.service.get(run_id)
            while view.state.status.value == "paused":
                digest = reviewed_terminal_digest(view.state)
                await consume(
                    components.service.stream_resume(
                        run_id,
                        ApprovalDecision.APPROVE,
                        action_digest=digest,
                    )
                )
                view = await components.service.get(run_id)
        result = {
            "status": view.state.status.value,
            "run_id": str(run_id),
            "completion": view.state.completion,
            "handoff_reason": view.state.handoff_reason,
            "output": view.state.output,
            "error": view.state.error,
            "turns": view.state.turns,
            "usage": view.state.usage.model_dump(),
            "provider": provider,
            "model": settings.resolved_model,
        }
        (output / "final.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result
    finally:
        await components.close()


async def main_async(args: argparse.Namespace, peer: TerminalPeer) -> None:
    line = await asyncio.to_thread(peer.reader.readline)
    initial = json.loads(line)
    if initial.get("type") != "start":
        raise ValueError("Missing start frame")
    receiver = asyncio.create_task(peer.receive())
    work = asyncio.create_task(run_runtime(peer, args.output, initial, args.provider, args.model))
    try:
        done, _ = await asyncio.wait([receiver, work], return_when=asyncio.FIRST_COMPLETED)
        if work not in done:
            work.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await work
            raise RuntimeError("Harbor bridge closed before runtime finished")
        result = await work
        peer.emit({"type": "done", "result": result})
        # The parent closes stdin immediately after the done frame. Draining EOF
        # avoids leaving a blocked reader thread behind during interpreter exit.
        await receiver
    except Exception as error:
        with contextlib.suppress(BrokenPipeError):
            peer.emit({"type": "error", "error_type": type(error).__name__})
        raise
    finally:
        if not work.done():
            work.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await work
        if not receiver.done():
            receiver.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider", choices=["deepseek", "demo"], default="deepseek")
    parser.add_argument("--model", default="deepseek-v4.1-flash")
    args = parser.parse_args()
    # Keep the protocol channel separate from SDK/telemetry diagnostics.
    peer = TerminalPeer(sys.stdin, sys.stdout)
    sys.stdout = sys.stderr
    peer.emit({"type": "ready", "pid": os.getpid()})
    asyncio.run(main_async(args, peer))


if __name__ == "__main__":
    main()
