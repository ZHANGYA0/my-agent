"""工具定义和执行上下文端口."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, Field, JsonValue

from my_agent.domain.models import (
    ConversationToolGrant,
    SessionPermission,
    SourceReference,
    ToolSpec,
)


class ToolProgress(BaseModel):
    """工具执行期间的有界进度事实。"""

    completed: int = Field(ge=0)
    total: int | None = Field(default=None, ge=0)
    unit: str = "items"
    message: str | None = None
    diagnostics: dict[str, JsonValue] = Field(default_factory=dict)


class ToolExecutionContext(BaseModel):
    """Runtime 传给工具的可信上下文, 不由模型提供."""

    run_id: UUID
    conversation_id: UUID | None = None
    workspace: Path
    # Trusted Run-start catalog, never populated from model arguments or rediscovered mid-run.
    skill_snapshot: dict[str, Any] = Field(default_factory=dict[str, Any])
    idempotency_key: str | None = None
    is_recovery: bool = False
    wait_deadline_at: datetime | None = None
    preconditions: dict[str, str] = Field(default_factory=dict[str, str])
    session_permission: SessionPermission | None = None
    session_authorizations: list[ConversationToolGrant] = Field(
        default_factory=list[ConversationToolGrant]
    )
    progress_reporter: Callable[[ToolProgress], Awaitable[None]] | None = Field(
        default=None, exclude=True
    )
    result_ref: str | None = Field(default=None, exclude=True)
    result_output_fits: Callable[[Any], bool] | None = Field(default=None, exclude=True)

    async def report_progress(self, progress: ToolProgress) -> None:
        if self.progress_reporter is not None:
            await self.progress_reporter(progress)


class AgentTool(Protocol):
    """一个工具必须同时提供公开 Schema 和异步执行方法."""

    @property
    def spec(self) -> ToolSpec: ...

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> Any: ...


@runtime_checkable
class ArgumentValidatingTool(Protocol):
    """Optional pure semantic checks before policy, approval, or external I/O."""

    def validate_arguments(self, arguments: dict[str, Any]) -> None: ...


@runtime_checkable
class SourceProducingTool(Protocol):
    """工具可把已验证输出映射成来源事实; Runtime 无需认识具体工具名。"""

    def source_references(self, result: Any) -> list[SourceReference]: ...


@runtime_checkable
class BoundedResultTool(Protocol):
    """Trusted tool code produces a final budgeted result; never spool it again."""

    @property
    def bounded_output(self) -> bool: ...


@runtime_checkable
class HumanInputTool(Protocol):
    """Trusted control port; external page text cannot request runtime suspension."""

    def human_input_request(self, result: Any) -> dict[str, Any]: ...

    async def resume_human(
        self, request: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]: ...
