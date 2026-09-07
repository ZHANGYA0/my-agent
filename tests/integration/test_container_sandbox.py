from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from my_agent.sandbox.container import DockerContainerSandbox
from my_agent.sandbox.protocol import CommandRequest

_DOCKER = os.environ.get("MY_AGENT_TEST_DOCKER")


@pytest.mark.skipif(_DOCKER is None, reason="requires a running Docker-compatible runtime")
@pytest.mark.asyncio
async def test_real_container_edits_workspace_and_exports_artifact(tmp_path: Path) -> None:
    sandbox = DockerContainerSandbox(tmp_path, docker_executable=_DOCKER or "docker")
    result = await sandbox.execute(
        CommandRequest(
            executable="python",
            arguments=[
                "-c",
                (
                    "from pathlib import Path; "
                    "Path('artifact.txt').write_text('sandbox-ok'); print('command-ok')"
                ),
            ],
            cwd=tmp_path,
        )
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "command-ok"
    assert (tmp_path / "artifact.txt").read_text(encoding="utf-8") == "sandbox-ok"


@pytest.mark.skipif(_DOCKER is None, reason="requires a running Docker-compatible runtime")
@pytest.mark.asyncio
async def test_real_container_denies_network_and_enforces_timeout(tmp_path: Path) -> None:
    sandbox = DockerContainerSandbox(tmp_path, docker_executable=_DOCKER or "docker")
    network = await sandbox.execute(
        CommandRequest(
            executable="python",
            arguments=[
                "-c",
                "import socket; socket.create_connection(('example.com', 80), timeout=1)",
            ],
            cwd=tmp_path,
            timeout_seconds=5,
        )
    )
    timeout = await sandbox.execute(
        CommandRequest(
            executable="python",
            arguments=["-c", "import time; time.sleep(10)"],
            cwd=tmp_path,
            timeout_seconds=0.2,
        )
    )

    assert network.exit_code != 0
    assert timeout.timed_out is True
    assert timeout.exit_code != 0


@pytest.mark.skipif(_DOCKER is None, reason="requires a running Docker-compatible runtime")
@pytest.mark.asyncio
async def test_real_container_cancellation_removes_running_container(tmp_path: Path) -> None:
    docker = _DOCKER or "docker"
    before = _running_agent_containers(docker)
    sandbox = DockerContainerSandbox(tmp_path, docker_executable=docker)
    execution = asyncio.create_task(
        sandbox.execute(
            CommandRequest(
                executable="python",
                arguments=["-c", "import time; time.sleep(30)"],
                cwd=tmp_path,
                timeout_seconds=60,
            )
        )
    )
    await asyncio.sleep(1)
    execution.cancel()

    with pytest.raises(asyncio.CancelledError):
        await execution

    assert _running_agent_containers(docker) == before


def _running_agent_containers(docker: str) -> set[str]:
    result = subprocess.run(
        [docker, "ps", "--filter", "name=my-agent-", "--format", "{{.Names}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return {line for line in result.stdout.splitlines() if line}
