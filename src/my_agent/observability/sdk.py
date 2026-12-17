"""Telemetry wiring kept at the application boundary."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from my_agent.observability.audit import (
    AuditSink,
    CompositeAuditSink,
    LoggingAuditSink,
    NoopAuditSink,
)
from my_agent.observability.content import ContentEncoder
from my_agent.observability.opentelemetry import OpenTelemetryObservability
from my_agent.observability.phoenix import DEFAULT_PORT, PhoenixExporter
from my_agent.observability.phoenix_http import HttpJournal
from my_agent.observability.protocol import Observability


@dataclass(frozen=True, slots=True)
class TelemetryOptions:
    service_name: str
    service_version: str
    environment: str
    sample_ratio: float
    audit_console_enabled: bool
    phoenix_port: int | None = DEFAULT_PORT
    http_archive: Path | None = None


@dataclass(slots=True)
class TelemetryBundle:
    observability: Observability
    audit: AuditSink
    shutdown: Callable[[], None]


def build_telemetry(
    options: TelemetryOptions, *, content: ContentEncoder | None = None
) -> TelemetryBundle:
    """Export asynchronously to the local Phoenix instance, never the global provider."""

    resource = Resource.create(
        {
            "service.name": options.service_name,
            "service.version": options.service_version,
            "deployment.environment.name": options.environment,
        }
    )
    trace_provider = TracerProvider(
        resource=resource,
        sampler=ParentBased(TraceIdRatioBased(options.sample_ratio)),
    )
    if options.phoenix_port is not None:
        journal = (
            HttpJournal(options.http_archive, content)
            if content is not None and options.http_archive is not None
            else None
        )
        trace_provider.add_span_processor(
            BatchSpanProcessor(
                PhoenixExporter(
                    options.phoenix_port,
                    resource=resource,
                    include_content=content is not None,
                    http_journal=journal,
                ),
                max_export_batch_size=16 if content is not None else 512,
                schedule_delay_millis=1000,
            )
        )

    meter_provider = MeterProvider(resource=resource)
    observability = OpenTelemetryObservability(
        trace_provider.get_tracer("my_agent.runtime"),
        meter=meter_provider.get_meter("my_agent.runtime"),
        content=content if options.phoenix_port is not None else None,
    )

    handlers: list[logging.Handler] = []
    audit_sinks: list[AuditSink] = []
    audit_logger = logging.getLogger(f"my_agent.audit.{id(trace_provider)}")
    audit_logger.setLevel(logging.INFO)
    audit_logger.propagate = False
    if options.audit_console_enabled:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(
            logging.Formatter(
                "%(levelname)s %(message)s event_type=%(agent_event_type)s "
                "run_id=%(agent_run_id)s conversation_id=%(agent_conversation_id)s "
                "event_id=%(agent_event_id)s sequence=%(agent_event_sequence)s "
                "sensitivity=%(agent_event_sensitivity)s "
                "schema_version=%(agent_event_schema_version)s"
            )
        )
        handlers.append(console_handler)
        audit_sinks.append(LoggingAuditSink(audit_logger))
    for handler in handlers:
        audit_logger.addHandler(handler)
    audit: AuditSink
    if len(audit_sinks) == 1:
        audit = audit_sinks[0]
    elif audit_sinks:
        audit = CompositeAuditSink(*audit_sinks)
    else:
        audit = NoopAuditSink()

    def shutdown() -> None:
        for handler in handlers:
            audit_logger.removeHandler(handler)
            handler.close()
        meter_provider.shutdown()
        trace_provider.shutdown()

    return TelemetryBundle(observability, audit, shutdown)
