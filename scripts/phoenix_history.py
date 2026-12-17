"""Preview historical traces from one local AgentEvent SQLite file. --send opts in."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from typing import Any, cast
from uuid import NAMESPACE_URL, uuid5

import httpx
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanContext, Status, StatusCode, TraceFlags

from my_agent.composition.database import resolve_database_url, sqlite_file
from my_agent.composition.settings import Settings
from my_agent.observability import semantics as sem
from my_agent.observability.content import ContentEncoder
from my_agent.observability.phoenix import MODEL_IO, TOOL_IO, PhoenixExporter, local_url
from my_agent.observability.protocol import TelemetryValue

_NAMES = {
    "run": sem.RUN_SPAN,
    "turn": sem.TURN_SPAN,
    "model": sem.MODEL_SPAN,
    "tool": sem.TOOL_SPAN,
}
# Never read full prompts, tool arguments, responses or exception messages into the exporter.
_QUERY = """
SELECT run_id, conversation_id, id, type, occurred_at, model_call_id,
       json_extract(payload,'$.turn') AS turn_no,
       json_extract(payload,'$.turn_id') AS turn_id,
       json_extract(payload,'$.call.call_id') AS tool_id,
       json_extract(payload,'$.call.name') AS tool,
       json_extract(payload,'$.model') AS model,
       json_extract(payload,'$.provider') AS provider,
       json_extract(payload,'$.usage.input_tokens') AS tokens_in,
       json_extract(payload,'$.usage.output_tokens') AS tokens_out,
       json_extract(payload,'$.estimated_cost_usd') AS cost
FROM agent_events
WHERE sensitivity != 'restricted' AND type IN (
    'run.started','run.completed','run.failed','run.cancelled',
    'turn.started','turn.completed','model.started','model.completed','model.failed',
    'tool.started','tool.completed','tool.failed')
ORDER BY run_id, sequence
"""


def _timestamp(value: str) -> int:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp()) * 1_000_000_000 + dt.microsecond * 1000


def _context(row: sqlite3.Row) -> SpanContext:
    # Stable IDs make re-export of the same event pair safe across process restarts.
    trace = uuid5(NAMESPACE_URL, f"my-agent/history/{row['run_id']}").int
    span = uuid5(NAMESPACE_URL, f"my-agent/history/{row['id']}").int >> 64
    return SpanContext(trace, span, False, TraceFlags(TraceFlags.SAMPLED))


def _pair_key(row: sqlite3.Row) -> tuple[str, str | int | None]:
    kind = row["type"].split(".")[0]
    key = {"run": "run_id", "turn": "turn_no", "model": "model_call_id", "tool": "tool_id"}
    return kind, row[key[kind]]


def _attributes(start: sqlite3.Row, end: sqlite3.Row, kind: str) -> dict[str, TelemetryValue]:
    attrs: dict[str, TelemetryValue] = {sem.RUN_ID: start["run_id"]}
    if kind == "run":
        attrs[sem.CONVERSATION_ID] = start["conversation_id"] or start["run_id"]
        attrs[sem.RUN_STATUS] = end["type"].split(".")[1]
    if kind == "model":
        for key, column in ((sem.INPUT_TOKENS, "tokens_in"), (sem.OUTPUT_TOKENS, "tokens_out")):
            if isinstance(end[column], int):
                attrs[key] = end[column]
        if end["cost"] is not None:
            attrs[sem.ESTIMATED_COST_USD] = float(end["cost"])
    for key, field in (
        (sem.TURN_ID, "turn_id"),
        (sem.MODEL_CALL_ID, "model_call_id"),
        (sem.MODEL_NAME, "model"),
        (sem.PROVIDER_NAME, "provider"),
        (sem.TOOL_NAME, "tool"),
        (sem.TOOL_CALL_ID, "tool_id"),
    ):
        if start[field] is not None:
            attrs[key] = start[field]
    return attrs


def _detail(
    db: sqlite3.Connection,
    start: sqlite3.Row,
    end: sqlite3.Row,
    kind: str,
    encoder: ContentEncoder,
    counts: Counter[str],
) -> ReadableSpan:
    # Phoenix ignores repeated IDs. Add a stable child to the original call without
    # charging its tokens or errors a second time.
    def body(row: sqlite3.Row) -> dict[str, Any]:
        data = db.execute(
            "SELECT payload FROM agent_events WHERE id=? AND sensitivity!='restricted'",
            (row["id"],),
        ).fetchone()
        return json.loads(data["payload"])

    first, last = body(start), body(end)
    attrs: dict[str, TelemetryValue] = {sem.RUN_ID: start["run_id"]}
    if kind == "model":
        attrs[sem.MODEL_CALL_ID] = start["model_call_id"]
        model_input = first.get("request")
        if isinstance(model_input, dict):
            attrs.update(encoder.encode("input", cast(dict[str, Any], model_input)))
            counts["model_inputs"] += 1
        else:
            attrs["my_agent.input_missing"] = True
            counts["missing_model_inputs"] += 1
        attrs.update(encoder.encode("output", last))
        counts["model_errors" if end["type"] == "model.failed" else "model_outputs"] += 1
    else:
        attrs[sem.TOOL_CALL_ID] = start["tool_id"]
        attrs.update(encoder.encode("input", first["call"]["arguments"]))
        attrs.update(encoder.encode("output", last.get("output", last.get("error_code"))))
        counts["tool_pairs"] += 1
    parent = _context(start)
    detail_id = uuid5(NAMESPACE_URL, f"my-agent/history/io/{start['id']}").int >> 64
    return ReadableSpan(
        name=MODEL_IO if kind == "model" else TOOL_IO,
        context=SpanContext(parent.trace_id, detail_id, False, TraceFlags(TraceFlags.SAMPLED)),
        parent=parent,
        attributes=attrs,
        start_time=_timestamp(start["occurred_at"]),
        end_time=_timestamp(end["occurred_at"]),
    )


def reconstruct(
    path: Path,
    counts: Counter[str],
    *,
    content: ContentEncoder | None = None,
    imported: set[tuple[int, int]] | None = None,
) -> Iterator[ReadableSpan]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for _, events in groupby(db.execute(_QUERY), key=lambda row: row["run_id"]):
            rows = list(events)
            if rows[0]["type"] != "run.started" or rows[-1]["type"] not in {
                "run.completed",
                "run.failed",
                "run.cancelled",
            }:
                counts["incomplete_runs"] += 1
                continue
            starts: dict[tuple[str, str | int | None], sqlite3.Row] = {}
            root = _context(rows[0])
            for row in rows:
                key = _pair_key(row)
                kind, correlation = key
                if correlation is None:
                    counts["unpaired_events"] += 1
                    continue
                if row["type"].endswith(".started"):
                    if key in starts:
                        counts["unpaired_events"] += 1
                    starts[key] = row
                    continue
                start = starts.pop(key, None)
                if start is None or _timestamp(row["occurred_at"]) < _timestamp(
                    start["occurred_at"]
                ):
                    counts["unpaired_events"] += 1
                    continue
                if content is not None:
                    if kind in ("model", "tool"):
                        parent = _context(start)
                        if (
                            imported is not None
                            and (parent.trace_id, parent.span_id) not in imported
                        ):
                            counts["not_in_history"] += 1
                            continue
                        yield _detail(db, start, row, kind, content, counts)
                    continue
                failed = row["type"].endswith(".failed")
                counts[kind] += 1
                # A tool can start after turn.completed. Only assert run-level parentage.
                yield ReadableSpan(
                    name=_NAMES[kind],
                    context=_context(start),
                    parent=None if kind == "run" else root,
                    attributes=_attributes(start, row, kind),
                    start_time=_timestamp(start["occurred_at"]),
                    end_time=_timestamp(row["occurred_at"]),
                    status=Status(StatusCode.ERROR if failed else StatusCode.OK),
                )
            counts["unpaired_events"] += len(starts)


def imported_calls(port: int) -> set[tuple[int, int]]:
    """Limit the backfill to existing parents, even as the event store grows."""
    calls: set[tuple[int, int]] = set()
    params = {"limit": "100"}
    with httpx.Client(base_url=local_url(port), trust_env=False, timeout=30) as client:
        while True:
            page = client.get("/v1/projects/my-agent-history/spans", params=params)
            page.raise_for_status()
            data = page.json()
            for span in data["data"]:
                if span["name"] in (sem.MODEL_SPAN, sem.TOOL_SPAN):
                    ctx = span["context"]
                    calls.add((int(ctx["trace_id"], 16), int(ctx["span_id"], 16)))
            if not data.get("next_cursor"):
                return calls
            params["cursor"] = data["next_cursor"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="SQLite file (default: configured event store)")
    parser.add_argument("--send", action="store_true", help="Write to local my-agent-history")
    parser.add_argument(
        "--backfill-content",
        action="store_true",
        help="Add redacted input/output children to previously imported calls",
    )
    args = parser.parse_args()
    settings = Settings()
    path = args.db or sqlite_file(resolve_database_url(settings.database_url))
    if path is None or not path.is_file():
        parser.error("Specify an existing AgentEvent SQLite file with --db.")
    counts: Counter[str] = Counter()
    content = ContentEncoder(settings.capture_secrets()) if args.backfill_content else None
    imported = imported_calls(settings.phoenix_port) if content and args.send else None
    spans = reconstruct(path, counts, content=content, imported=imported)
    if args.send:
        from itertools import batched

        exporter = PhoenixExporter(
            settings.phoenix_port, history=True, include_content=args.backfill_content
        )
        try:
            for batch in batched(spans, 8 if content else 128):
                if exporter.export(batch) != SpanExportResult.SUCCESS:
                    raise SystemExit("Phoenix export failed. Check the local server and retry.")
        finally:
            exporter.shutdown()
    else:
        for _ in spans:
            pass
    print("accepted by Phoenix" if args.send else "dry run", dict(counts))


if __name__ == "__main__":
    main()
