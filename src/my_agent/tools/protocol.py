"""工具定义和执行上下文端口."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel

from my_agent.domain.models import ToolSpec


class ToolExecutionContext(BaseModel):
    """Runtime 传给工具的可信上下文, 不由模型提供."""

    run_id: UUID
    workspace: Path
    idempotency_key: str | None = None
    is_recovery: bool = False


class AgentTool(Protocol):
    """一个工具必须同时提供公开 Schema 和异步执行方法."""

    @property
    def spec(self) -> ToolSpec: ...

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> Any: ...
