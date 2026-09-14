"""Bounded, redacted in-process Trace projection for the local workbench."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from threading import Lock

from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from pydantic import BaseModel, Field

from my_agent.observability.semantics import CONVERSATION_ID, ERROR_TYPE

type SafeAttribute = str | bool | int | float


class SpanRecord(BaseModel):
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    name: str
    started_at: datetime
    ended_at: datetime
    duration_ms: float = Field(ge=0)
    status: str
    attributes: dict[str, SafeAttribute] = Field(default_factory=dict)


class SpanLatencySummary(BaseModel):
    name: str
    count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    p50_ms: float = Field(ge=0)
    p95_ms: float = Field(ge=0)


class ObservabilitySnapshot(BaseModel):
    spans: list[SpanRecord]
    latency: list[SpanLatencySummary]


class RecentSpanStore:
    """A lossy projection; restart or eviction never changes Runtime state."""

    def __init__(self, max_spans: int = 5_000) -> None:
        if max_spans < 1:
            raise ValueError("max_spans must be positive.")
        self._records: deque[SpanRecord] = deque(maxlen=max_spans)
        self._lock = Lock()

    def add(self, record: SpanRecord) -> None:
        with self._lock:
            self._records.append(record)

    def snapshot(
        self,
        *,
        conversation_id: str | None = None,
        limit: int = 200,
    ) -> ObservabilitySnapshot:
        with self._lock:
            records = list(self._records)
        if conversation_id is not None:
            trace_ids = {
                record.trace_id
                for record in records
                if record.attributes.get(CONVERSATION_ID) == conversation_id
            }
            records = [record for record in records if record.trace_id in trace_ids]
        selected = records[-limit:]
        grouped: dict[str, list[SpanRecord]] = {}
        for record in records:
            grouped.setdefault(record.name, []).append(record)
        latency = [
            SpanLatencySummary(
                name=name,
                count=len(items),
                error_count=sum(item.status == "error" for item in items),
                p50_ms=_percentile([item.duration_ms for item in items], 0.50),
                p95_ms=_percentile([item.duration_ms for item in items], 0.95),
            )
            for name, items in sorted(grouped.items())
        ]
        return ObservabilitySnapshot(spans=selected, latency=latency)


class RecentSpanProcessor(SpanProcessor):
    def __init__(self, store: RecentSpanStore) -> None:
        self._store = store

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        del span, parent_context

    def on_end(self, span: ReadableSpan) -> None:
        try:
            if span.start_time is None or span.end_time is None:
                return
            context = span.context
            if context is None:
                return
            attributes = _safe_attributes(span.attributes or {})
            status = "error" if attributes.get(ERROR_TYPE) is not None else "ok"
            self._store.add(
                SpanRecord(
                    trace_id=f"{context.trace_id:032x}",
                    span_id=f"{context.span_id:016x}",
                    parent_span_id=(
                        f"{span.parent.span_id:016x}" if span.parent is not None else None
                    ),
                    name=span.name,
                    started_at=datetime.fromtimestamp(span.start_time / 1_000_000_000, UTC),
                    ended_at=datetime.fromtimestamp(span.end_time / 1_000_000_000, UTC),
                    duration_ms=(span.end_time - span.start_time) / 1_000_000,
                    status=status,
                    attributes=attributes,
                )
            )
        except Exception:
            return

    def shutdown(self) -> None:
        return


def _safe_attributes(
    attributes: Mapping[str, str | bool | int | float | Sequence[str | bool | int | float]],
) -> dict[str, SafeAttribute]:
    return {
        name: value
        for name, value in attributes.items()
        if isinstance(value, str | bool | int | float)
    }


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = round((len(ordered) - 1) * percentile)
    return round(ordered[index], 3)
