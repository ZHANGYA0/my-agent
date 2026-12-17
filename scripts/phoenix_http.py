"""Match local HTTP attempts to existing Phoenix model calls. Preview unless --send."""

from __future__ import annotations

import argparse
import hashlib
from collections import Counter
from collections.abc import Iterator, Mapping
from typing import Any

import httpx
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanContext, TraceFlags

from my_agent.composition.settings import Settings
from my_agent.composition.user_config import system_home
from my_agent.observability import semantics as sem
from my_agent.observability.content import ContentEncoder
from my_agent.observability.phoenix import PhoenixExporter, local_url
from my_agent.observability.phoenix_http import HTTP_SPAN, HttpJournal


def spans(client: httpx.Client, project: str, name: str) -> Iterator[dict[str, Any]]:
    params = {"limit": "25", "name": name}
    while True:
        response = client.get(f"/v1/projects/{project}/spans", params=params)
        if response.status_code == 404:
            return
        response.raise_for_status()
        page = response.json()
        for span in page["data"]:
            if span["name"] == name:
                yield span
        if not page.get("next_cursor"):
            break
        params["cursor"] = page["next_cursor"]


def fingerprint(attributes: Mapping[str, Any]) -> str:
    digest = hashlib.sha256()
    for key in (
        "input.value",
        "output.value",
        "http.attempt",
        "http.state",
        "http.exchange_id",
        "http.response.status_code",
        "http.gateway_attempt",
        "http.sdk_retry_count",
        "http.request.headers",
        "http.response.headers",
        "http.request.method",
        "url.full",
    ):
        value = str(attributes.get(key, "")).encode()
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)
    return digest.hexdigest()


def compare(row: dict[str, Any], expected: tuple[str, str, str], encoder: ContentEncoder) -> str:
    """Never classify a wrong parent, changed status or different body as verified."""
    if (row["context"]["trace_id"], row["parent_id"]) != expected[:2]:
        return "mismatched"
    attrs = dict(row["attributes"])
    if fingerprint(attrs) == expected[2]:
        return "verified"
    # Older spans may retain query parameters that are masked on newer exports.
    # Flag the discrepancy separately. Never write back to either database.
    for key in ("input.value", "output.value"):
        if isinstance(attrs.get(key), str):
            attrs[key] = encoder.wire(attrs[key].encode()).decode()
    if fingerprint(attrs) == expected[2]:
        return "redaction_difference"
    return "mismatched"


def process(
    client: httpx.Client,
    project: str,
    journal: HttpJournal,
    port: int,
    *,
    send: bool,
    verify: bool,
) -> Counter[str]:
    counts: Counter[str] = Counter()
    expected: dict[str, tuple[str, str, str]] = {}
    exporter = PhoenixExporter(
        port,
        history=project == "my-agent-history",
        include_content=True,
        http_journal=journal,
    )
    try:
        for model in spans(client, project, sem.MODEL_SPAN):
            attrs, ctx = model["attributes"], model["context"]
            run_id, call_id = attrs.get(sem.RUN_ID), attrs.get(sem.MODEL_CALL_ID)
            if not run_id or not call_id:
                continue
            parent = SpanContext(
                int(ctx["trace_id"], 16),
                int(ctx["span_id"], 16),
                False,
                TraceFlags(TraceFlags.SAMPLED),
            )
            for attempt in journal.attempts(parent, run_id, call_id):
                assert attempt.context is not None and attempt.attributes is not None
                sid = f"{attempt.context.span_id:016x}"
                expected[sid] = (ctx["trace_id"], ctx["span_id"], fingerprint(attempt.attributes))
                counts["attempts"] += 1
                counts[str(attempt.attributes["http.state"])] += 1
                if attempt.attributes["http.attempt"] != 1:
                    counts["additional_attempts"] += 1
                if send and exporter.export_http(attempt) != SpanExportResult.SUCCESS:
                    raise SystemExit("HTTP export failed. Check local Phoenix and retry.")
    finally:
        exporter.shutdown()
    if verify:
        for row in spans(client, project, HTTP_SPAN):
            key = row["context"]["span_id"]
            if key not in expected:
                continue
            counts[compare(row, expected.pop(key), journal.encoder)] += 1
        counts["missing"] = len(expected)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--send", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    config = Settings()
    journal = HttpJournal(
        config.api_capture_directory or system_home() / "api-exchanges",
        ContentEncoder(config.capture_secrets()),
    )
    if not journal.path.is_file():
        parser.error("Local HTTP journal not found.")
    port = config.phoenix_port
    total: Counter[str] = Counter()
    with httpx.Client(base_url=local_url(port), trust_env=False, timeout=60) as client:
        for project in ("my-agent", "my-agent-history"):
            counts = process(client, project, journal, port, send=args.send, verify=args.verify)
            print(project, dict(counts), flush=True)
            total.update(counts)
    if total["redaction_difference"]:
        print("Warning: prior Phoenix bodies contain values masked by the current policy.")
    if total["missing"] or total["mismatched"] or not total["attempts"]:
        raise SystemExit("No matches or incomplete verification. Check Phoenix ingestion.")


if __name__ == "__main__":
    main()
