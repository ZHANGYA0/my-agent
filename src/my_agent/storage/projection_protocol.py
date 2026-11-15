"""可丢弃数据库投影端口; AgentEvent 始终是唯一事实源。"""

from __future__ import annotations

from collections.abc import Collection
from typing import Protocol, runtime_checkable
from uuid import UUID

from pydantic import BaseModel

from my_agent.artifacts.models import ArtifactMetadata
from my_agent.domain.events import AgentEvent, SensitivityLevel


class ConversationSearchHit(BaseModel):
    conversation_id: UUID
    run_id: UUID
    event_id: UUID
    role: str
    snippet: str
    sensitivity: SensitivityLevel


class ProjectionStore(Protocol):
    async def apply(self, event: AgentEvent) -> None: ...

    async def rebuild(self, events: list[AgentEvent]) -> None: ...

    async def search_conversations(
        self,
        query: str,
        *,
        limit: int = 20,
        include_restricted: bool = False,
        conversation_ids: Collection[UUID] | None = None,
    ) -> list[ConversationSearchHit]: ...

    async def list_artifacts(
        self,
        conversation_id: UUID,
        *,
        include_restricted: bool = False,
    ) -> list[ArtifactMetadata]: ...


class ProjectionStatus(BaseModel):
    dirty: bool = False
    last_error_type: str | None = None


@runtime_checkable
class IncrementalProjectionReader(Protocol):
    """Optional shared-database adapter: read facts beyond its persisted cursors."""

    async def load_pending_events(self) -> list[AgentEvent]: ...
