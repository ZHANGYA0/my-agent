"""Local-only Phoenix transport. Keep OpenInference conventions out of the runtime."""

from __future__ import annotations

from collections.abc import Sequence

import httpx
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Status, StatusCode

from my_agent.observability import semantics as sem
from my_agent.observability.opentelemetry import TelemetryPolicy
from my_agent.observability.phoenix_http import HTTP_KEYS, HTTP_SPAN, HttpJournal

DEFAULT_PORT = 6006
_KINDS = {sem.RUN_SPAN: "AGENT", sem.MODEL_SPAN: "LLM", sem.TOOL_SPAN: "TOOL"}
_KEYS = {
    sem.CONVERSATION_ID: "session.id",
    sem.MODEL_NAME: "llm.model_name",
    sem.PROVIDER_NAME: "llm.provider",
    sem.INPUT_TOKENS: "llm.token_count.prompt",
    sem.OUTPUT_TOKENS: "llm.token_count.completion",
    sem.ESTIMATED_COST_USD: "llm.cost.total",
    sem.TOOL_NAME: "tool.name",
}
_POLICY = TelemetryPolicy()
_NOISY = {sem.STORAGE_SPAN, sem.PROJECTION_APPLY_SPAN, sem.PROJECTION_REBUILD_SPAN}
MODEL_IO = "agent.model.io"
TOOL_IO = "agent.tool.io"
_IO_KEYS = {
    "input.value",
    "output.value",
    "input.mime_type",
    "output.mime_type",
    "my_agent.input_capture_failed",
    "my_agent.output_capture_failed",
    "my_agent.input_missing",
}


def local_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def _project(
    span: ReadableSpan,
    resource: Resource,
    include_content: bool = False,
    *,
    include_http: bool = False,
) -> ReadableSpan:
    # Only copy known scalar attributes. Do not forward ambient resource tags,
    # exception events, status descriptions or baggage from other instrumentation.
    attrs = _POLICY.filter_attributes(
        {k: v for k, v in (span.attributes or {}).items() if isinstance(v, str | int | float)}
    )
    attrs["openinference.span.kind"] = _KINDS.get(span.name, "CHAIN")
    if include_http and span.name == HTTP_SPAN:
        for key, value in (span.attributes or {}).items():
            if (key in _IO_KEYS or key in HTTP_KEYS) and isinstance(value, str | int):
                attrs[key] = value
    if include_content and span.name in (sem.MODEL_SPAN, sem.TOOL_SPAN, MODEL_IO, TOOL_IO):
        for key, value in (span.attributes or {}).items():
            if key in _IO_KEYS and isinstance(value, str | bool):
                attrs[key] = value
    for source, target in _KEYS.items():
        if source in attrs:
            attrs[target] = attrs[source]
    if sem.INPUT_TOKENS in attrs and sem.OUTPUT_TOKENS in attrs:
        attrs["llm.token_count.total"] = int(attrs[sem.INPUT_TOKENS]) + int(
            attrs[sem.OUTPUT_TOKENS]
        )
    if resource.attributes.get("my_agent.reconstructed"):
        attrs["my_agent.reconstructed"] = True
        # Phoenix resolves session IDs globally. A later live follow-up must stay
        # in the live project even when its original conversation was imported.
        if "session.id" in attrs:
            attrs["session.id"] = f"history:{attrs['session.id']}"
    failed = span.status.status_code == StatusCode.ERROR or attrs.get(sem.RUN_STATUS) == "failed"
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=resource,
        attributes=attrs,
        start_time=span.start_time,
        end_time=span.end_time,
        status=Status(StatusCode.ERROR if failed else StatusCode.OK),
        instrumentation_scope=span.instrumentation_scope,
    )


class PhoenixExporter(SpanExporter):
    """OTLP/HTTP with no proxy, redirects, credentials or retry backlog when offline."""

    def __init__(
        self,
        port: int,
        *,
        history: bool = False,
        resource: Resource | None = None,
        include_content: bool = False,
        http_journal: HttpJournal | None = None,
    ) -> None:
        self._include_content = include_content
        self._journal = http_journal if include_content else None
        service = {
            k: v
            for k, v in (resource or Resource({})).attributes.items()
            if k in {"service.name", "service.version", "deployment.environment.name"}
        }
        self._resource = Resource(
            {
                **service,
                "openinference.project.name": "my-agent-history" if history else "my-agent",
                "my_agent.reconstructed": history,
            }
        )
        self._client = httpx.Client(
            base_url=local_url(port),
            trust_env=False,
            follow_redirects=False,
            timeout=10 if history else httpx.Timeout(5.0 if include_content else 1.0, connect=0.2),
        )

    def _send(self, selected: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            payload = encode_spans(selected)
            response = self._client.post(
                "/v1/traces",
                content=payload.SerializeToString(),
                headers={"Content-Type": "application/x-protobuf"},
            )
            response.raise_for_status()
        except httpx.HTTPError:
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def export_http(self, attempt: ReadableSpan) -> SpanExportResult:
        if self._journal is None or attempt.name != HTTP_SPAN:
            return SpanExportResult.FAILURE
        return self._send([_project(attempt, self._resource, include_http=True)])

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        selected = [
            _project(span, self._resource, self._include_content)
            for span in spans
            if span.name not in _NOISY or span.status.status_code == StatusCode.ERROR
        ]
        if not selected:
            return SpanExportResult.SUCCESS
        result = self._send(selected)
        if self._journal is None or result != SpanExportResult.SUCCESS:
            return result
        # Resolve bodies only after the parent is accepted. Never hold large HTTP
        # bodies in the SDK queue or attach the same usage to a second LLM span.
        for span in selected:
            if span.name != sem.MODEL_SPAN or span.context is None:
                continue
            attrs = span.attributes or {}
            run_id, call_id = attrs.get(sem.RUN_ID), attrs.get(sem.MODEL_CALL_ID)
            if not isinstance(run_id, str) or not isinstance(call_id, str):
                continue
            try:
                for attempt in self._journal.attempts(span.context, run_id, call_id):
                    if self.export_http(attempt) != SpanExportResult.SUCCESS:
                        result = SpanExportResult.FAILURE
            except Exception:
                # Incomplete archives must not discard independent model calls.
                result = SpanExportResult.FAILURE
        return result

    def shutdown(self) -> None:
        self._client.close()
