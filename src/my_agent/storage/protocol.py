"""事件存储端口.

Runtime 只依赖这个 Protocol. 内存、SQLite 和 PostgreSQL 都必须表现出相同语义.
"""

from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel


class ConcurrencyError(RuntimeError):
    """事件序号与调用方预期不一致, 表示可能存在并发写者."""

    pass


class EventStore(Protocol):
    """Append-only EventStore 的最小稳定协议."""

    async def append(
        self,
        run_id: UUID,
        event_type: EventType,
        payload: dict[str, Any],
        *,
        expected_sequence: int | None = None,
        conversation_id: UUID | None = None,
        parent_run_id: UUID | None = None,
        parent_event_id: UUID | None = None,
        model_call_id: UUID | None = None,
        approval_id: UUID | None = None,
        artifact_id: str | None = None,
        sensitivity: SensitivityLevel | None = None,
    ) -> AgentEvent: ...

    async def load(self, run_id: UUID) -> list[AgentEvent]: ...

    async def load_after(self, run_id: UUID, sequence: int) -> list[AgentEvent]: ...

    async def load_latest(self, run_id: UUID) -> AgentEvent | None: ...

    async def load_conversation(self, conversation_id: UUID) -> list[AgentEvent]: ...

    async def load_all(self) -> list[AgentEvent]: ...

    async def close(self) -> None: ...
