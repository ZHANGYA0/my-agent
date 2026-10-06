"""工作区受限的本地进程 Sandbox adapter.

重要安全边界: 该实现降低误操作风险, 但与宿主机共享用户权限和系统调用,
所以不能用于执行恶意或不可信代码.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
from pathlib import Path

from my_agent.sandbox.capture import capture_process_output
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.results import LocalToolResultStore


class LocalProcessSandbox:
    """限制 cwd、环境和超时的无 shell 进程执行器.

    真正的不可信任务需要使用实现同一 Protocol 的容器或微虚拟机 backend.
    max_output_bytes 暂留作兼容参数; 输出由工具结果层保存和预览, 不在此处截断.
    """

    def __init__(
        self,
        workspace: Path,
        *,
        max_output_bytes: int = 1_000_000,
        result_store: LocalToolResultStore | None = None,
    ) -> None:
        self._workspace = workspace.resolve()
        self._result_store = result_store
        del max_output_bytes

    def workspace_path(self, path: Path) -> str:
        resolved = path.resolve()
        if not resolved.is_relative_to(self._workspace):
            raise PermissionError(f"Path escapes workspace: {resolved}")
        return str(resolved)

    async def execute(self, request: CommandRequest) -> CommandResult:
        """校验边界后执行程序, 超时则终止并返回结构化结果."""

        cwd = request.cwd.resolve()
        # cwd 必须以解析后的真实路径为准, 防止 `..` 逃逸工作区.
        if not cwd.is_relative_to(self._workspace):
            raise PermissionError(f"Command cwd escapes workspace: {cwd}")

        # 不把宿主机全部环境变量传给子进程, 避免无意泄露 API Key 等凭据.
        inherited = {
            key: value
            for key in ("PATH", "PATHEXT", "SYSTEMROOT", "TEMP", "TMP")
            if (value := os.environ.get(key)) is not None
        }
        environment = {**inherited, **request.environment}
        # create_subprocess_exec 不启动 shell, 参数不会被当作管道或重定向语法解释.
        process = await asyncio.create_subprocess_exec(
            request.executable,
            *request.arguments,
            cwd=cwd,
            env=environment,
            stdin=asyncio.subprocess.PIPE if request.stdin is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=os.name != "nt",
            creationflags=(
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                if os.name == "nt"
                else 0
            ),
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
                terminate=lambda: self._terminate_process_tree(process),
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

    @staticmethod
    async def _terminate_process_tree(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            await killer.wait()
        else:
            os.killpg(process.pid, signal.SIGKILL)
