from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from my_agent.domain.events import AgentEvent, EventType
from my_agent.observability.audit import LoggingAuditSink
from my_agent.observability.event_metrics import EventMetricProjector
from my_agent.observability.opentelemetry import OpenTelemetryObservability
from my_agent.observability.protocol import NoopObservability, TelemetryValue
from my_agent.observability.sandbox import ObservedSandboxBackend
from my_agent.observability.sdk import TelemetryOptions, build_telemetry
from my_agent.observability.semantics import (
    CONVERSATION_ID,
    COST_USAGE_METRIC,
    EVENT_COUNT_METRIC,
    METRIC_EVENT_TYPE,
    METRIC_TOKEN_DIRECTION,
    MODEL_COUNT_METRIC,
    RUN_ID,
    RUN_SPAN,
    SANDBOX_BACKEND,
    SANDBOX_EXIT_CODE,
    SANDBOX_SPAN,
    SANDBOX_TIMED_OUT,
    TOKEN_USAGE_METRIC,
)
from my_agent.sandbox.protocol import CommandRequest, CommandResult


class _MetricRecorder(NoopObservability):
    def __init__(self) -> None:
        self.counts: list[tuple[str, int, dict[str, TelemetryValue]]] = []
        self.values: list[tuple[str, int | float, dict[str, TelemetryValue]]] = []

    def increment(
        self,
        name: str,
        value: int = 1,
        attributes: dict[str, TelemetryValue] | None = None,
    ) -> None:
        self.counts.append((name, value, attributes or {}))

    def record(
        self,
        name: str,
        value: int | float,
        attributes: dict[str, TelemetryValue] | None = None,
    ) -> None:
        self.values.append((name, value, attributes or {}))


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class _Sandbox:
    def __init__(self) -> None:
        self.request: CommandRequest | None = None

    def workspace_path(self, path: Path) -> str:
        return str(path)

    async def execute(self, request: CommandRequest) -> CommandResult:
        self.request = request
        return CommandResult(exit_code=7, stdout="PRIVATE-OUT", stderr="PRIVATE-ERR")


def _event(event_type: EventType, payload: dict[str, Any]) -> AgentEvent:
    return AgentEvent(run_id=uuid4(), sequence=1, type=event_type, payload=payload)


def test_event_metrics_are_low_cardinality_projections() -> None:
    recorder = _MetricRecorder()
    projector = EventMetricProjector(recorder)
    projector.record(
        _event(
            EventType.MODEL_COMPLETED,
            {
                "provider": "demo",
                "usage": {"input_tokens": 11, "output_tokens": 5},
                "estimated_cost_usd": "0.25",
                "private": "TOP-SECRET",
            },
        )
    )

    assert (EVENT_COUNT_METRIC, 1, {METRIC_EVENT_TYPE: "model.completed"}) in recorder.counts
    assert any(name == MODEL_COUNT_METRIC for name, _, _ in recorder.counts)
    assert {
        (value, attributes[METRIC_TOKEN_DIRECTION])
        for name, value, attributes in recorder.counts
        if name == TOKEN_USAGE_METRIC
    } == {(11, "input"), (5, "output")}
    assert (COST_USAGE_METRIC, 0.25, {}) in recorder.values
    assert "TOP-SECRET" not in repr((recorder.counts, recorder.values))


def test_audit_log_contains_only_event_envelope_metadata() -> None:
    logger = logging.getLogger(f"test.audit.{uuid4()}")
    logger.propagate = False
    handler = _ListHandler()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    event = _event(EventType.MESSAGE_COMPLETED, {"content": "TOP-SECRET"})

    LoggingAuditSink(logger).record(event)

    assert len(handler.records) == 1
    record = handler.records[0]
    assert record.getMessage() == "agent_event"
    assert record.agent_event_type == "message.completed"
    assert str(event.run_id) == record.agent_run_id
    assert "TOP-SECRET" not in repr(record.__dict__)
    logger.removeHandler(handler)


async def test_sandbox_span_excludes_command_and_output(tmp_path: Path) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    observability = OpenTelemetryObservability(provider.get_tracer("sandbox-test"))
    inner = _Sandbox()
    sandbox = ObservedSandboxBackend(inner, backend_name="local", observability=observability)

    result = await sandbox.execute(
        CommandRequest(
            executable="PRIVATE-COMMAND",
            arguments=["TOP-SECRET"],
            cwd=tmp_path,
        )
    )
    provider.force_flush()

    assert result.exit_code == 7
    span = exporter.get_finished_spans()[0]
    assert span.name == SANDBOX_SPAN
    assert span.attributes == {
        SANDBOX_BACKEND: "local",
        SANDBOX_EXIT_CODE: 7,
        SANDBOX_TIMED_OUT: False,
    }
    assert "PRIVATE" not in repr(span.attributes)
    assert "TOP-SECRET" not in repr(span.attributes)
    assert inner.request is not None
    assert inner.request.environment["traceparent"].startswith("00-")
    provider.shutdown()


def test_local_trace_projection_is_available_without_external_telemetry() -> None:
    bundle = build_telemetry(
        TelemetryOptions(
            enabled=False,
            service_name="my-agent-test",
            service_version="test",
            environment="test",
            sample_ratio=1.0,
            otlp_endpoint=None,
            otlp_headers=None,
            export_interval_seconds=10,
            audit_console_enabled=False,
        )
    )
    conversation_id = str(uuid4())
    with bundle.observability.start_span(
        RUN_SPAN,
        {RUN_ID: str(uuid4()), CONVERSATION_ID: conversation_id},
    ):
        with bundle.observability.start_span(SANDBOX_SPAN, {SANDBOX_BACKEND: "local"}):
            pass

    snapshot = bundle.recent_spans.snapshot(conversation_id=conversation_id)

    assert {span.name for span in snapshot.spans} == {RUN_SPAN, SANDBOX_SPAN}
    run = next(span for span in snapshot.spans if span.name == RUN_SPAN)
    sandbox = next(span for span in snapshot.spans if span.name == SANDBOX_SPAN)
    assert sandbox.trace_id == run.trace_id
    assert sandbox.parent_span_id == run.span_id
    assert {summary.name for summary in snapshot.latency} == {RUN_SPAN, SANDBOX_SPAN}
    bundle.shutdown()
