from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.sandbox.container import DockerContainerSandbox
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


@pytest.mark.asyncio
async def test_container_sandbox_applies_isolation_and_mounts_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[tuple[Any, ...]] = []

    class FakeProcess:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"ok", b""

    async def fake_subprocess(*arguments: Any, **kwargs: Any) -> FakeProcess:
        del kwargs
        commands.append(arguments)
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)
    sandbox = DockerContainerSandbox(tmp_path, docker_executable="docker-test")

    result = await sandbox.execute(
        CommandRequest(
            executable="python",
            arguments=["-c", "print('ok')"],
            cwd=tmp_path,
            environment={"CASE_ID": "sandbox-contract"},
        )
    )

    command = commands[0]
    assert result.stdout == "ok"
    assert command[:2] == ("docker-test", "run")
    assert ("--network", "none") == command[command.index("--network") :][:2]
    assert "--read-only" in command
    assert command[command.index("--user") + 1] == "65532:65532"
    assert "no-new-privileges:true" in command
    assert "ALL" in command
    mount = str(command[command.index("--mount") + 1])
    assert f"source={tmp_path}" in mount
    assert "target=/workspace" in mount
    assert command[-4:] == ("python:3.13-alpine", "python", "-c", "print('ok')")


def test_container_sandbox_rejects_non_allowlisted_network(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not allowlisted"):
        DockerContainerSandbox(tmp_path, network="bridge")
