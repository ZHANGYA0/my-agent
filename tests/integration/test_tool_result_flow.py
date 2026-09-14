from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.domain.models import ToolCall
from my_agent.sandbox.local import LocalProcessSandbox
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
    command = RunCommandTool(LocalProcessSandbox(tmp_path, max_output_bytes=2_000_000))
    reader = ReadToolResultTool(result_store)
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
                "arguments": ["-c", "print('x' * 1050000 + 'END-MARKER')"],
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

    tail = await reader.execute(
        {
            "ref": envelope["result_ref"],
            "offset_bytes": envelope["total_bytes"] - 512,
            "limit_bytes": 512,
        },
        context,
    )
    assert "END-MARKER" in tail["content"]
    assert tail["has_more"] is False
