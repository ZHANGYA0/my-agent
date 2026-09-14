"""EventStore decorator: 投影失败不能回滚或伪造已经持久化的事实。"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.observability.protocol import NoopObservability, Observability
from my_agent.observability.semantics import (
    PROJECTION_APPLY_SPAN,
    PROJECTION_EVENT_COUNT,
    PROJECTION_EVENT_TYPE,
    PROJECTION_REBUILD_SPAN,
    RUN_ID,
)
from my_agent.storage.projection_protocol import ProjectionStatus, ProjectionStore
from my_agent.storage.protocol import EventStore


class ProjectingEventStore:
    def __init__(
        self,
        source: EventStore,
        projections: ProjectionStore,
        observability: Observability | None = None,
    ) -> None:
        self._source = source
        self._projections = projections
        self._status = ProjectionStatus()
        self._observability = observability or NoopObservability()

    @property
    def projection_status(self) -> ProjectionStatus:
        return self._status.model_copy()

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
    ) -> AgentEvent:
        event = await self._source.append(
            run_id,
            event_type,
            payload,
            expected_sequence=expected_sequence,
            conversation_id=conversation_id,
            parent_run_id=parent_run_id,
            parent_event_id=parent_event_id,
            model_call_id=model_call_id,
            approval_id=approval_id,
            artifact_id=artifact_id,
            sensitivity=sensitivity,
        )
        with self._observability.start_span(
            PROJECTION_APPLY_SPAN,
            {RUN_ID: str(run_id), PROJECTION_EVENT_TYPE: event.type.value},
        ) as span:
            try:
                await self._projections.apply(event)
            except Exception as error:
                span.set_error(type(error).__name__)
                self._status = ProjectionStatus(dirty=True, last_error_type=type(error).__name__)
        return event

    async def rebuild_projections(self) -> None:
        events = await self._source.load_all()
        with self._observability.start_span(
            PROJECTION_REBUILD_SPAN, {PROJECTION_EVENT_COUNT: len(events)}
        ) as span:
            try:
                await self._projections.rebuild(events)
            except Exception as error:
                span.set_error(type(error).__name__)
                self._status = ProjectionStatus(dirty=True, last_error_type=type(error).__name__)
                raise
            self._status = ProjectionStatus()

    async def load(self, run_id: UUID) -> list[AgentEvent]:
        return await self._source.load(run_id)

    async def load_after(self, run_id: UUID, sequence: int) -> list[AgentEvent]:
        return await self._source.load_after(run_id, sequence)

    async def load_latest(self, run_id: UUID) -> AgentEvent | None:
        return await self._source.load_latest(run_id)

    async def load_conversation(self, conversation_id: UUID) -> list[AgentEvent]:
        return await self._source.load_conversation(conversation_id)

    async def load_all(self) -> list[AgentEvent]:
        return await self._source.load_all()

    async def close(self) -> None:
        await self._source.close()
