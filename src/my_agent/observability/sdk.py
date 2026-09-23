"""Telemetry wiring kept at the application boundary."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from my_agent.observability.audit import (
    AuditSink,
    CompositeAuditSink,
    LoggingAuditSink,
    NoopAuditSink,
)
from my_agent.observability.opentelemetry import OpenTelemetryObservability
from my_agent.observability.protocol import Observability
from my_agent.observability.recent import RecentSpanProcessor, RecentSpanStore


@dataclass(frozen=True, slots=True)
class TelemetryOptions:
    service_name: str
    service_version: str
    environment: str
    sample_ratio: float
    audit_console_enabled: bool


@dataclass(slots=True)
class TelemetryBundle:
    observability: Observability
    audit: AuditSink
    recent_spans: RecentSpanStore
    shutdown: Callable[[], None]


def build_telemetry(options: TelemetryOptions) -> TelemetryBundle:
    """Build local trace projection and in-process metrics."""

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
    recent_spans = RecentSpanStore()
    trace_provider.add_span_processor(RecentSpanProcessor(recent_spans))

    meter_provider = MeterProvider(resource=resource)
    observability = OpenTelemetryObservability(
        trace_provider.get_tracer("my_agent.runtime"),
        meter=meter_provider.get_meter("my_agent.runtime"),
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

    return TelemetryBundle(observability, audit, recent_spans, shutdown)
