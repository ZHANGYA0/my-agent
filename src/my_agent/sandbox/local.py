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

from my_agent.sandbox.protocol import CommandRequest, CommandResult


class LocalProcessSandbox:
    """限制 cwd、环境、超时和输出的无 shell 进程执行器.

    真正的不可信任务需要使用实现同一 Protocol 的容器或微虚拟机 backend.
    """

    def __init__(self, workspace: Path, *, max_output_bytes: int = 1_000_000) -> None:
        self._workspace = workspace.resolve()
        self._max_output_bytes = max_output_bytes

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
            # 超时后结束整个进程树, 而不只杀直接子进程.
            await self._terminate_process_tree(process)
            stdout, stderr = await process.communicate()
            timed_out = True
        except asyncio.CancelledError:
            await self._terminate_process_tree(process)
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

    def _truncate(self, value: bytes) -> tuple[bytes, bool]:
        """限制回填给模型和事件库的输出大小."""

        if len(value) <= self._max_output_bytes:
            return value, False
        return value[: self._max_output_bytes], True
