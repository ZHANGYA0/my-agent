"""只记录事件元数据的脱敏审计投影."""

from __future__ import annotations

import logging
from contextlib import suppress
from typing import Protocol

from opentelemetry._logs import Logger, SeverityNumber

from my_agent.domain.events import AgentEvent


class AuditSink(Protocol):
    def record(self, event: AgentEvent) -> None: ...


class NoopAuditSink:
    def record(self, event: AgentEvent) -> None:
        del event


class LoggingAuditSink:
    """Log body 固定, 仅附加可关联且不含正文的事件信封元数据."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def record(self, event: AgentEvent) -> None:
        self._logger.info(
            "agent_event",
            extra={
                "agent_event_type": event.type.value,
                "agent_run_id": str(event.run_id),
                "agent_conversation_id": str(event.resolved_conversation_id),
                "agent_event_id": str(event.id),
                "agent_event_sequence": event.sequence,
                "agent_event_sensitivity": event.sensitivity.value,
                "agent_event_schema_version": event.schema_version,
            },
        )


class OpenTelemetryAuditSink:
    """Emit the same safe envelope through the OpenTelemetry Logs API."""

    def __init__(self, logger: Logger) -> None:
        self._logger = logger

    def record(self, event: AgentEvent) -> None:
        self._logger.emit(
            body="agent_event",
            severity_number=SeverityNumber.INFO,
            severity_text="INFO",
            attributes={
                "agent.event.type": event.type.value,
                "agent.run.id": str(event.run_id),
                "agent.conversation.id": str(event.resolved_conversation_id),
                "agent.event.id": str(event.id),
                "agent.event.sequence": event.sequence,
                "agent.event.sensitivity": event.sensitivity.value,
                "agent.event.schema_version": event.schema_version,
            },
        )


class CompositeAuditSink:
    def __init__(self, *sinks: AuditSink) -> None:
        self._sinks = sinks

    def record(self, event: AgentEvent) -> None:
        for sink in self._sinks:
            with suppress(Exception):
                sink.record(event)
