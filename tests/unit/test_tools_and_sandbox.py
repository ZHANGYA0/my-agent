from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import CommandRequest
from my_agent.tools.builtin.files import ReadTextFileTool, WriteTextFileTool
from my_agent.tools.protocol import ToolExecutionContext


@pytest.mark.asyncio
async def test_file_tools_stay_inside_workspace(tmp_path: Path) -> None:
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    writer = WriteTextFileTool()
    reader = ReadTextFileTool()

    await writer.execute({"path": "notes/test.txt", "content": "hello"}, context)

    assert await reader.execute({"path": "notes/test.txt"}, context) == "hello"
    with pytest.raises(PermissionError):
        await reader.execute({"path": "../outside.txt"}, context)


@pytest.mark.asyncio
async def test_local_sandbox_rejects_external_cwd(tmp_path: Path) -> None:
    sandbox = LocalProcessSandbox(tmp_path)
    with pytest.raises(PermissionError):
        await sandbox.execute(
            CommandRequest(executable="python", arguments=["--version"], cwd=tmp_path.parent)
        )
