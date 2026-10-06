"""使用 Docker CLI 的最小容器 Sandbox adapter."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path, PurePosixPath
from uuid import uuid4

from my_agent.sandbox.capture import capture_process_output
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.results import LocalToolResultStore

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
        result_store: LocalToolResultStore | None = None,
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
        self._result_store = result_store
        # Compatibility only: irreversible truncation before result capture is disabled.
        del max_output_bytes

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
        stdout_writer = (
            self._result_store.open_capture(request.capture_run_id, "stdout.txt")
            if self._result_store is not None and request.capture_run_id is not None else None
        )
        stderr_writer = (
            self._result_store.open_capture(request.capture_run_id, "stderr.txt")
            if self._result_store is not None and request.capture_run_id is not None else None
        )
        try:
            stdout, stderr, timed_out = await capture_process_output(
                process,
                stdin=request.stdin.encode("utf-8") if request.stdin is not None else None,
                timeout_seconds=request.timeout_seconds,
                terminate=lambda: self._remove_container(container_name),
                stdout_sink=stdout_writer,
                stderr_sink=stderr_writer,
            )
        except BaseException:
            if stdout_writer is not None:
                stdout_writer.abort()
            if stderr_writer is not None:
                stderr_writer.abort()
            raise
        saved_stdout = stdout_writer.finish() if stdout_writer is not None else None
        saved_stderr = stderr_writer.finish() if stderr_writer is not None else None

        return CommandResult(
            exit_code=process.returncode if process.returncode is not None else -1,
            stdout=stdout.decode(errors="replace"),
            stderr=stderr.decode(errors="replace"),
            timed_out=timed_out,
            truncated=(
                stdout_writer is not None
                and stderr_writer is not None
                and (stdout_writer.total_bytes > 4_096 or stderr_writer.total_bytes > 4_096)
            ),
            stdout_ref=saved_stdout.ref if saved_stdout is not None else None,
            stderr_ref=saved_stderr.ref if saved_stderr is not None else None,
            stdout_total_bytes=(stdout_writer.total_bytes if stdout_writer is not None else None),
            stderr_total_bytes=(stderr_writer.total_bytes if stderr_writer is not None else None),
            capture_error=(
                stdout_writer.error or stderr_writer.error
                if stdout_writer is not None and stderr_writer is not None else None
            ),
            recoverable=(
                stdout_writer.error is None and stderr_writer.error is None
                if stdout_writer is not None and stderr_writer is not None else True
            ),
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
