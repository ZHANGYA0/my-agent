"""使用 Docker CLI 的最小容器 Sandbox adapter."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path, PurePosixPath
from uuid import uuid4

from my_agent.sandbox.protocol import CommandRequest, CommandResult

_ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DockerContainerSandbox:
    """在短生命周期 Linux 容器中执行命令, 只挂载指定工作区."""

    def __init__(
        self,
        workspace: Path,
        *,
        image: str = "python:3.13-alpine",
        docker_executable: str = "docker",
        network: str = "none",
        allowed_networks: frozenset[str] = frozenset({"none"}),
        memory_limit: str = "256m",
        cpu_limit: float = 1.0,
        pids_limit: int = 128,
        user: str = "65532:65532",
        max_output_bytes: int = 1_000_000,
    ) -> None:
        if network not in allowed_networks:
            raise ValueError(f"Docker network is not allowlisted: {network}")
        if cpu_limit <= 0:
            raise ValueError("cpu_limit must be positive")
        if pids_limit <= 0:
            raise ValueError("pids_limit must be positive")
        self._workspace = workspace.resolve()
        self._image = image
        self._docker_executable = docker_executable
        self._network = network
        self._memory_limit = memory_limit
        self._cpu_limit = cpu_limit
        self._pids_limit = pids_limit
        self._user = user
        self._max_output_bytes = max_output_bytes

    def workspace_path(self, path: Path) -> str:
        resolved = path.resolve()
        if not resolved.is_relative_to(self._workspace):
            raise PermissionError(f"Path escapes workspace: {resolved}")
        relative = resolved.relative_to(self._workspace)
        return PurePosixPath("/workspace", *relative.parts).as_posix()

    async def execute(self, request: CommandRequest) -> CommandResult:
        """执行一次无 shell 命令, 超时或取消时强制移除容器."""

        cwd = request.cwd.resolve()
        if not cwd.is_relative_to(self._workspace):
            raise PermissionError(f"Command cwd escapes workspace: {cwd}")
        invalid_names = [
            name for name in request.environment if not _ENVIRONMENT_NAME.fullmatch(name)
        ]
        if invalid_names:
            raise ValueError(f"Invalid environment variable name: {invalid_names[0]}")

        relative_cwd = cwd.relative_to(self._workspace)
        container_cwd = PurePosixPath("/workspace", *relative_cwd.parts).as_posix()
        container_name = f"my-agent-{uuid4().hex}"
        mount = f"type=bind,source={self._workspace},target=/workspace"
        if request.workspace_access == "read":
            mount = f"{mount},readonly"
        command = [
            self._docker_executable,
            "run",
            "--rm",
            "--name",
            container_name,
            *(["-i"] if request.stdin is not None else []),
            "--network",
            self._network,
            "--memory",
            self._memory_limit,
            "--cpus",
            str(self._cpu_limit),
            "--pids-limit",
            str(self._pids_limit),
            "--user",
            self._user,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=64m",
            "--mount",
            mount,
            "--workdir",
            container_cwd,
        ]
        for name, value in request.environment.items():
            command.extend(["--env", f"{name}={value}"])
        command.extend([self._image, request.executable, *request.arguments])

        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            communication = (
                process.communicate(request.stdin.encode("utf-8"))
                if request.stdin is not None
                else process.communicate()
            )
            stdout, stderr = await asyncio.wait_for(
                communication,
                timeout=request.timeout_seconds,
            )
            timed_out = False
        except TimeoutError:
            await self._remove_container(container_name)
            stdout, stderr = await process.communicate()
            timed_out = True
        except asyncio.CancelledError:
            await self._remove_container(container_name)
            await process.communicate()
            raise

        stdout, stdout_cut = self._truncate(stdout)
        stderr, stderr_cut = self._truncate(stderr)
        return CommandResult(
            exit_code=process.returncode if process.returncode is not None else -1,
            stdout=stdout.decode(errors="replace"),
            stderr=stderr.decode(errors="replace"),
            timed_out=timed_out,
            truncated=stdout_cut or stderr_cut,
        )

    async def _remove_container(self, container_name: str) -> None:
        cleanup = await asyncio.create_subprocess_exec(
            self._docker_executable,
            "rm",
            "--force",
            container_name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await cleanup.wait()

    def _truncate(self, value: bytes) -> tuple[bytes, bool]:
        if len(value) <= self._max_output_bytes:
            return value, False
        return value[: self._max_output_bytes], True
