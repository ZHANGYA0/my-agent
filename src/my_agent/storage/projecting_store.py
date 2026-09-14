"""EventStore decorator: 投影失败不能回滚或伪造已经持久化的事实。"""

from __future__ import annotations

from contextlib import suppress
from typing import Any
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.observability.audit import AuditSink, NoopAuditSink
from my_agent.observability.event_metrics import EventMetricProjector
from my_agent.observability.protocol import NoopObservability, Observability
from my_agent.observability.semantics import (
    PROJECTION_APPLY_SPAN,
    PROJECTION_EVENT_COUNT,
    PROJECTION_EVENT_TYPE,
    PROJECTION_REBUILD_SPAN,
    RUN_ID,
    STORAGE_EVENT_COUNT,
    STORAGE_OPERATION,
    STORAGE_SPAN,
)
from my_agent.storage.projection_protocol import ProjectionStatus, ProjectionStore
from my_agent.storage.protocol import EventStore


class ProjectingEventStore:
    def __init__(
        self,
        source: EventStore,
        projections: ProjectionStore,
        observability: Observability | None = None,
        audit: AuditSink | None = None,
    ) -> None:
        self._source = source
        self._projections = projections
        self._status = ProjectionStatus()
        self._observability = observability or NoopObservability()
        self._event_metrics = EventMetricProjector(self._observability)
        self._audit = audit or NoopAuditSink()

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
        with self._observability.start_span(
            STORAGE_SPAN,
            {RUN_ID: str(run_id), STORAGE_OPERATION: "append"},
        ) as span:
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
            span.set_attribute(STORAGE_EVENT_COUNT, 1)
        # Metrics 和审计只是事实事件的可丢弃投影; 任何失败都不能重试 append.
        self._event_metrics.record(event)
        with suppress(Exception):
            self._audit.record(event)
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
        with self._observability.start_span(
            STORAGE_SPAN, {STORAGE_OPERATION: "load_all_for_rebuild"}
        ) as storage_span:
            events = await self._source.load_all()
            storage_span.set_attribute(STORAGE_EVENT_COUNT, len(events))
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
        with self._observability.start_span(
            STORAGE_SPAN, {RUN_ID: str(run_id), STORAGE_OPERATION: "load_run"}
        ) as span:
            events = await self._source.load(run_id)
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def load_after(self, run_id: UUID, sequence: int) -> list[AgentEvent]:
        with self._observability.start_span(
            STORAGE_SPAN, {RUN_ID: str(run_id), STORAGE_OPERATION: "load_after"}
        ) as span:
            events = await self._source.load_after(run_id, sequence)
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def load_latest(self, run_id: UUID) -> AgentEvent | None:
        with self._observability.start_span(
            STORAGE_SPAN, {RUN_ID: str(run_id), STORAGE_OPERATION: "load_latest"}
        ) as span:
            event = await self._source.load_latest(run_id)
            span.set_attribute(STORAGE_EVENT_COUNT, int(event is not None))
            return event

    async def load_conversation(self, conversation_id: UUID) -> list[AgentEvent]:
        with self._observability.start_span(
            STORAGE_SPAN, {STORAGE_OPERATION: "load_conversation"}
        ) as span:
            events = await self._source.load_conversation(conversation_id)
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def load_all(self) -> list[AgentEvent]:
        with self._observability.start_span(STORAGE_SPAN, {STORAGE_OPERATION: "load_all"}) as span:
            events = await self._source.load_all()
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def close(self) -> None:
        with self._observability.start_span(STORAGE_SPAN, {STORAGE_OPERATION: "close"}):
            await self._source.close()
