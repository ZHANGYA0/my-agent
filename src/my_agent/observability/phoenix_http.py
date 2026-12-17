"""Read physical attempts from the local HTTP journal on the exporter thread."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import SpanContext, Status, StatusCode, TraceFlags

from my_agent.observability import semantics as sem
from my_agent.observability.content import ContentEncoder
from my_agent.observability.protocol import TelemetryValue

HTTP_SPAN = "agent.model.http"
HTTP_KEYS = {
    "http.request.method",
    "url.full",
    "http.request.headers",
    "http.response.headers",
    "http.response.status_code",
    "http.exchange_id",
    "http.attempt",
    "http.gateway_attempt",
    "http.sdk_retry_count",
    "http.summary_attempt",
    "http.purpose",
    "http.state",
    "http.response.complete",
    "http.redacted",
    "http.request.bytes",
    "http.response.bytes",
    "http.request.encoding",
    "http.response.encoding",
    "http.error",
    "http.provider",
}


def _ns(iso: str) -> int:
    dt = datetime.fromisoformat(iso)
    return int(dt.timestamp()) * 1_000_000_000 + dt.microsecond * 1000


def _body(db: sqlite3.Connection, meta: dict[str, Any], direction: str) -> bytes:
    chunks = db.execute(
        "SELECT content FROM chunks WHERE exchange_id=? AND direction=? ORDER BY sequence",
        (meta["id"], direction),
    )
    data = b"".join(row[0] for row in chunks)
    if hashlib.sha256(data).hexdigest() != meta[f"{direction}_sha256"]:
        raise ValueError("Inconsistent HTTP journal digest")
    return data


class HttpJournal:
    def __init__(self, directory: Path, encoder: ContentEncoder) -> None:
        self.path = directory / "exchanges.sqlite3"
        self.encoder = encoder

    def attempts(
        self,
        parent: SpanContext,
        run_id: str,
        call_id: str,
    ) -> Iterator[ReadableSpan]:
        if not self.path.is_file():
            return
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            # Finished exchanges are immutable. Exhaust the cursor before yielding
            # so a slow OTLP request cannot pin a WAL snapshot on the busy journal.
            rows = db.execute(
                """SELECT metadata FROM exchanges WHERE run_id=?
                   AND json_extract(metadata,'$.model_call_id')=?
                   AND json_extract(metadata,'$.purpose') IN ('model','model_recovery','summary')
                   ORDER BY position""",
                (run_id, call_id),
            ).fetchall()
            for attempt, (row,) in enumerate(rows, 1):
                meta = json.loads(row)
                if (
                    meta.get("run_id") != run_id
                    or meta.get("model_call_id") != call_id
                    or not meta.get("ended_at")
                ):
                    continue
                yield self._span(db, parent, meta, attempt)

    def _span(
        self,
        db: sqlite3.Connection,
        parent: SpanContext,
        meta: dict[str, Any],
        attempt: int,
    ) -> ReadableSpan:
        code = meta["status_code"]
        attrs: dict[str, TelemetryValue] = {
            sem.RUN_ID: meta["run_id"],
            sem.MODEL_CALL_ID: meta["model_call_id"],
            "http.exchange_id": meta["id"],
            "http.attempt": attempt,
            "http.state": meta["state"],
            "http.purpose": meta["purpose"],
            "http.provider": meta["provider"],
            "http.request.method": meta["method"],
            "url.full": self.encoder.wire(meta["url"].encode()).decode(),
            "http.response.complete": meta["response_complete"],
            "http.redacted": meta["redacted"],
        }
        if code is not None:
            attrs["http.response.status_code"] = code
        for key in ("gateway_attempt", "summary_attempt"):
            if key in meta:
                attrs[f"http.{key}"] = meta[key]
        retries = meta["request_headers"].get("x-stainless-retry-count", "")
        if retries.isdecimal():
            attrs["http.sdk_retry_count"] = int(retries)
        if meta.get("error_type"):
            attrs[sem.ERROR_TYPE] = meta["error_type"]
        if meta.get("error"):
            attrs["http.error"] = self.encoder.wire(meta["error"].encode()).decode()
        for direction, side in (("request", "input"), ("response", "output")):
            attrs[f"http.{direction}.headers"] = self.encoder.headers(meta[f"{direction}_headers"])
            data = _body(db, meta, direction)
            safe = self.encoder.wire(data)
            attrs[f"http.{direction}.bytes"] = len(data)
            if data != safe:
                attrs["http.redacted"] = True
            try:
                attrs[f"{side}.value"] = safe.decode("utf-8")
            except UnicodeDecodeError:
                attrs[f"{side}.value"] = base64.b64encode(safe).decode("ascii")
                attrs[f"http.{direction}.encoding"] = "base64"
            attrs[f"{side}.mime_type"] = "text/plain"
        sid = uuid5(NAMESPACE_URL, f"my-agent/http/{parent.span_id}/{meta['id']}").int >> 64
        ok = meta["response_complete"] and code is not None and code < 400
        return ReadableSpan(
            name=HTTP_SPAN,
            parent=parent,
            context=SpanContext(parent.trace_id, sid, False, TraceFlags(TraceFlags.SAMPLED)),
            attributes=attrs,
            start_time=_ns(meta["started_at"]),
            end_time=_ns(meta["ended_at"]),
            status=Status(StatusCode.OK if ok else StatusCode.ERROR),
        )
