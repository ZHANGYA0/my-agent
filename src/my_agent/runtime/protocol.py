"""面向 Application 层公开的 Agent Runtime 端口."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Protocol
from uuid import UUID

from my_agent.domain.events import AgentEvent
from my_agent.domain.models import (
    ApprovalDecision,
    ApprovalScope,
    ModelProviderCapabilities,
    RunBudget,
    SessionPermissionLevel,
)


class AgentRuntime(Protocol):
    """新建和恢复 run 都以异步事件流形式暴露."""

    @property
    def model_capabilities(self) -> ModelProviderCapabilities: ...

    def start(
        self,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
        run_id: UUID | None = None,
        workspace: Path | None = None,
        permission_level: SessionPermissionLevel = SessionPermissionLevel.DEFAULT,
    ) -> AsyncIterator[AgentEvent]: ...

    def resume(
        self,
        run_id: UUID,
        decision: ApprovalDecision,
        *,
        action_digest: str | None = None,
        scope: ApprovalScope = ApprovalScope.ONCE,
        denial_reason: str | None = None,
    ) -> AsyncIterator[AgentEvent]: ...

    def recover(self, run_id: UUID) -> AsyncIterator[AgentEvent]: ...

    def continue_human(self, run_id: UUID) -> AsyncIterator[AgentEvent]: ...

    async def cancel(self, run_id: UUID) -> AgentEvent: ...

    async def steer(self, run_id: UUID, user_input: str) -> AgentEvent: ...

    def retry(
        self, run_id: UUID, *, new_run_id: UUID | None = None
    ) -> AsyncIterator[AgentEvent]: ...

    def undo(
        self, conversation_id: UUID, *, new_run_id: UUID | None = None
    ) -> AsyncIterator[AgentEvent]: ...

    def set_session_permission(
        self,
        conversation_id: UUID,
        level: SessionPermissionLevel,
    ) -> AsyncIterator[AgentEvent]: ...

    def revoke_authorization(
        self,
        conversation_id: UUID,
        grant_event_id: UUID,
        *,
        new_run_id: UUID | None = None,
    ) -> AsyncIterator[AgentEvent]: ...

    def compact(
        self, conversation_id: UUID, *, new_run_id: UUID | None = None
    ) -> AsyncIterator[AgentEvent]: ...

    def follow_up(
        self,
        conversation_id: UUID,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
        run_id: UUID | None = None,
    ) -> AsyncIterator[AgentEvent]: ...
