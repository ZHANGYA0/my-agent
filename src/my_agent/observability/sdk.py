"""OpenTelemetry SDK wiring kept at the application boundary."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import unquote

from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from my_agent.observability.audit import (
    AuditSink,
    CompositeAuditSink,
    LoggingAuditSink,
    NoopAuditSink,
    OpenTelemetryAuditSink,
)
from my_agent.observability.opentelemetry import OpenTelemetryObservability
from my_agent.observability.protocol import Observability
from my_agent.observability.recent import RecentSpanProcessor, RecentSpanStore


@dataclass(frozen=True, slots=True)
class TelemetryOptions:
    enabled: bool
    service_name: str
    service_version: str
    environment: str
    sample_ratio: float
    otlp_endpoint: str | None
    otlp_headers: str | None
    export_interval_seconds: int
    audit_console_enabled: bool


@dataclass(slots=True)
class TelemetryBundle:
    observability: Observability
    audit: AuditSink
    recent_spans: RecentSpanStore
    shutdown: Callable[[], None]


def build_telemetry(options: TelemetryOptions) -> TelemetryBundle:
    """Build isolated SDK providers without mutating process-global providers."""

    resource = Resource.create(
        {
            "service.name": options.service_name,
            "service.version": options.service_version,
            "deployment.environment.name": options.environment,
        }
    )
    headers = _parse_headers(options.otlp_headers) if options.enabled else None
    trace_provider = TracerProvider(
        resource=resource,
        sampler=ParentBased(TraceIdRatioBased(options.sample_ratio)),
    )
    recent_spans = RecentSpanStore()
    trace_provider.add_span_processor(RecentSpanProcessor(recent_spans))
    metric_readers: list[PeriodicExportingMetricReader] = []
    if options.enabled and options.otlp_endpoint is not None:
        trace_provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(
                    endpoint=_signal_endpoint(options.otlp_endpoint, "traces"),
                    headers=headers,
                )
            )
        )
        metric_readers.append(
            PeriodicExportingMetricReader(
                OTLPMetricExporter(
                    endpoint=_signal_endpoint(options.otlp_endpoint, "metrics"),
                    headers=headers,
                ),
                export_interval_millis=options.export_interval_seconds * 1_000,
            )
        )
    meter_provider = MeterProvider(resource=resource, metric_readers=metric_readers)
    observability = OpenTelemetryObservability(
        trace_provider.get_tracer("my_agent.runtime"),
        meter=meter_provider.get_meter("my_agent.runtime"),
    )

    logger_provider: LoggerProvider | None = None
    handlers: list[logging.Handler] = []
    audit_sinks: list[AuditSink] = []
    audit_logger = logging.getLogger(f"my_agent.audit.{id(trace_provider)}")
    audit_logger.setLevel(logging.INFO)
    audit_logger.propagate = False
    if options.enabled and options.otlp_endpoint is not None:
        logger_provider = LoggerProvider(resource=resource)
        logger_provider.add_log_record_processor(
            BatchLogRecordProcessor(
                OTLPLogExporter(
                    endpoint=_signal_endpoint(options.otlp_endpoint, "logs"),
                    headers=headers,
                )
            )
        )
        audit_sinks.append(OpenTelemetryAuditSink(logger_provider.get_logger("my_agent.audit")))
    if options.enabled and options.audit_console_enabled:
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
        if logger_provider is not None:
            logger_provider.shutdown()
        meter_provider.shutdown()
        trace_provider.shutdown()

    return TelemetryBundle(observability, audit, recent_spans, shutdown)


def _signal_endpoint(base_endpoint: str, signal: str) -> str:
    return f"{base_endpoint.rstrip('/')}/v1/{signal}"


def _parse_headers(raw_headers: str | None) -> dict[str, str] | None:
    if raw_headers is None or not raw_headers.strip():
        return None
    headers: dict[str, str] = {}
    for item in raw_headers.split(","):
        name, separator, value = item.partition("=")
        if not separator or not name.strip():
            raise ValueError("Telemetry OTLP headers must use comma-separated name=value pairs.")
        headers[unquote(name.strip())] = unquote(value.strip())
    return headers
