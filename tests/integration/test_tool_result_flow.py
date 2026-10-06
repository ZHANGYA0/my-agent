from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.domain.events import EventType
from my_agent.domain.models import ToolCall
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.command import RunCommandTool
from my_agent.tools.builtin.results import ReadToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


@pytest.mark.asyncio
async def test_real_process_large_output_is_preserved_and_readable(tmp_path: Path) -> None:
    run_id = uuid4()
    progress: list[ToolProgress] = []

    async def record_progress(item: ToolProgress) -> None:
        progress.append(item)

    result_store = LocalToolResultStore(tmp_path / "tool-results")
    command = RunCommandTool(LocalProcessSandbox(tmp_path, max_output_bytes=1_000))
    events = InMemoryEventStore()
    reader = ReadToolResultTool(result_store, events)
    registry = ToolRegistry([command, reader])
    executor = DefaultToolExecutor(registry, result_store=result_store)
    context = ToolExecutionContext(
        run_id=run_id,
        workspace=tmp_path,
        progress_reporter=record_progress,
    )

    output = await executor.execute(
        ToolCall(
            call_id="real-large-command",
            name="run_command",
            arguments={
                "executable": sys.executable,
                "arguments": [
                    "-c",
                    "import sys; print('x' * 1050000 + 'END-MARKER'); "
                    "print('STDERR-END', file=sys.stderr)",
                ],
            },
        ),
        context,
    )
    envelope = json.loads(output)

    assert [item.completed for item in progress] == [0, 1]
    assert envelope["truncated"] is True
    assert envelope["total_bytes"] > 1_000_000
    assert envelope["result_ref"].startswith(f"tool-result://{run_id}/")
    assert envelope["artifact_id"] == f"sha256:{envelope['sha256']}"

    await events.append(
        run_id, EventType.RUN_STARTED,
        {"input": "inspect", "model": "test", "instructions": "safe"},
    )
    await events.append(
        run_id, EventType.TOOL_COMPLETED,
        {"call": {"call_id": "real-large-command", "name": "run_command", "arguments": {}},
         "output": output, "artifact_ids": [envelope["artifact_id"]]},
    )

    tail = await reader.execute(
        {
            "ref": envelope["result_ref"],
            "offset_bytes": envelope["total_bytes"] - 512,
            "limit_bytes": 512,
        },
        context,
    )
    assert "END-MARKER" in tail["content"]
    assert "STDERR-END" in tail["content"]
    assert tail["has_more"] is False


@pytest.mark.asyncio
async def test_command_streams_directly_to_result_store(tmp_path: Path) -> None:
    run_id = uuid4()
    result_store = LocalToolResultStore(tmp_path / "direct-results")
    command = RunCommandTool(LocalProcessSandbox(tmp_path, result_store=result_store))
    executor = DefaultToolExecutor(ToolRegistry([command]), result_store=result_store)
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)
    outcome = await executor.execute(
        ToolCall(
            call_id="direct-stream",
            name="run_command",
            arguments={
                "executable": sys.executable,
                "arguments": ["-c", "print('x' * 1050000 + 'TAIL-SAVED')"],
            },
        ),
        context,
    )
    result = json.loads(outcome)
    assert result["stdout_total_bytes"] > 1_000_000
    assert result["stdout_ref"].startswith(f"tool-result://{run_id}/")
    assert result["truncated"] is True
    assert "TAIL-SAVED" in result["stdout"]
    assert len(outcome) < 6_000
    events = InMemoryEventStore()
    await events.append(
        run_id, EventType.RUN_STARTED,
        {"input": "inspect", "model": "test", "instructions": "safe"},
        expected_sequence=0,
    )
    await events.append(
        run_id, EventType.TOOL_COMPLETED,
        {"call": {"call_id": "direct-stream", "name": "run_command", "arguments": {}},
         "output": outcome},
        expected_sequence=1,
    )
    tail = await ReadToolResultTool(result_store, events).execute(
        {"ref": result["stdout_ref"], "tail_bytes": 32}, context
    )
    assert "TAIL-SAVED" in tail["content"]
    metadata = await ReadToolResultTool(result_store, events).execute(
        {"ref": f"tool-event://{run_id}/direct-stream", "tail_bytes": 4096}, context
    )
    assert result["stdout_ref"] in metadata["content"]


@pytest.mark.asyncio
async def test_command_capture_quota_warns_without_failing_command(tmp_path: Path) -> None:
    run_id = uuid4()
    result_store = LocalToolResultStore(tmp_path / "quota-results", max_capture_bytes=1_000)
    command = RunCommandTool(LocalProcessSandbox(tmp_path, result_store=result_store))
    executor = DefaultToolExecutor(ToolRegistry([command]), result_store=result_store)
    outcome = await executor.execute(
        ToolCall(
            call_id="quota-stream",
            name="run_command",
            arguments={"executable": sys.executable, "arguments": ["-c", "print('x' * 10000)"]},
        ),
        ToolExecutionContext(run_id=run_id, workspace=tmp_path),
    )
    result = json.loads(outcome)
    assert result["exit_code"] == 0
    assert result["recoverable"] is False
    assert result["capture_error"] == "capture_quota_exceeded"
    assert result["stdout_ref"] is None
