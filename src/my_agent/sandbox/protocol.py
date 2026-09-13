"""命令执行隔离层的稳定端口和数据对象."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field


class CommandRequest(BaseModel):
    """一次无 shell 命令请求及资源边界."""

    executable: str
    arguments: list[str] = Field(default_factory=list)
    cwd: Path
    environment: dict[str, str] = Field(default_factory=dict)
    stdin: str | None = None
    workspace_access: Literal["read", "write"] = "write"
    timeout_seconds: float = Field(default=30, gt=0, le=600)


class CommandResult(BaseModel):
    """可序列化的进程结果, 可直接写入工具事件."""

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False


class SandboxBackend(Protocol):
    """本地进程、容器或微虚拟机 backend 共用的执行协议."""

    def workspace_path(self, path: Path) -> str: ...

    async def execute(self, request: CommandRequest) -> CommandResult: ...
