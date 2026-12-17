from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace.export import SpanExportResult

from my_agent.observability.content import ContentEncoder
from my_agent.observability.phoenix import MODEL_IO, PhoenixExporter
from scripts.phoenix_history import reconstruct


def test_history_only_exports_matched_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "events.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TABLE agent_events (
            run_id, conversation_id, id, type, occurred_at, model_call_id, payload,
            sensitivity, sequence)""")
        for index, (name, data) in enumerate(
            [
                ("run.started", {"input": "PRIVATE"}),
                ("model.started", {"model": "demo", "request": "PRIVATE"}),
                ("model.completed", {"usage": {"input_tokens": 12, "output_tokens": 5}}),
                ("tool.started", {"call": {"call_id": "missing-end"}}),
                ("run.failed", {"error": "PRIVATE"}),
                ("run.started", {}),
            ]
        ):
            db.execute(
                "INSERT INTO agent_events VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    "r" if index < 5 else "unfinished",
                    "session",
                    str(index),
                    name,
                    f"2026-01-01 00:00:0{index}",
                    "m" if name.startswith("model") else None,
                    json.dumps(data),
                    "internal",
                    index,
                ),
            )
        db.commit()

    original = path.read_bytes()
    counts: Counter[str] = Counter()
    spans = list(reconstruct(path, counts))
    assert counts == {"run": 1, "model": 1, "incomplete_runs": 1, "unpaired_events": 1}
    model, root = spans
    assert model.parent == root.context
    assert model.end_time - model.start_time == 1_000_000_000
    assert root.status.is_ok is False
    assert [s.context for s in reconstruct(path, Counter())] == [s.context for s in spans]
    assert path.read_bytes() == original

    batches: list[bytes] = []

    def capture(client: httpx.Client, url: str, *, content: bytes, **kwargs: object):
        batches.append(content)
        return httpx.Response(200, request=httpx.Request("POST", client.base_url.join(url)))

    monkeypatch.setattr(httpx.Client, "post", capture)
    exporter = PhoenixExporter(6006, history=True)
    try:
        assert exporter.export(spans) == SpanExportResult.SUCCESS
    finally:
        exporter.shutdown()
    assert b"PRIVATE" not in batches[0]
    assert b"my-agent-history" in batches[0]
    assert b"history:session" in batches[0]
    request = ExportTraceServiceRequest.FromString(batches[0])
    attributes = request.resource_spans[0].scope_spans[0].spans[0].attributes
    assert {a.key: a.value.int_value for a in attributes}["llm.token_count.total"] == 17

    imported = {(model.context.trace_id, model.context.span_id)}
    details = list(reconstruct(path, Counter(), content=ContentEncoder([]), imported=imported))
    assert len(details) == 1
    detail = details[0]
    assert detail.name == MODEL_IO and detail.parent == model.context
    assert detail.context.trace_id == root.context.trace_id
    assert detail.context.span_id != model.context.span_id
    assert detail.attributes["my_agent.input_missing"] is True
    assert "input.value" not in detail.attributes
    assert json.loads(detail.attributes["output.value"])["usage"]["input_tokens"] == 12
    assert not list(reconstruct(path, Counter(), content=ContentEncoder([]), imported=set()))
    assert original == path.read_bytes()


def test_capture_handles_long_nested_tool_arguments_without_changing_originals() -> None:
    long_text = "中文" * 10_000
    payload = {
        "arguments": {"password": "EXAMPLE", "auth_token": "PRIVATE"},
        "text": long_text,
        "child": ["Bearer NOTAREALTOKEN", "KNOWN-VALUE"],
    }
    encoded = ContentEncoder(["KNOWN-VALUE"]).encode("input", payload)
    assert encoded["input.mime_type"] == "application/json"
    value = encoded["input.value"]
    assert json.loads(value)["text"] == long_text
    assert all(key not in value for key in ["KNOWN-VALUE", "NOTAREALTOKEN", "EXAMPLE", "PRIVATE"])
    assert payload["arguments"]["password"] == "EXAMPLE"


@pytest.mark.asyncio
async def test_real_runtime_submits_both_sides_of_calls_only_when_enabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr

    from my_agent.composition.bootstrap import build_container
    from my_agent.composition.settings import Settings

    batches: list[bytes] = []

    def capture(client: httpx.Client, url: str, *, content: bytes, **kwargs: object):
        batches.append(content)
        return httpx.Response(200, request=httpx.Request("POST", client.base_url.join(url)))

    monkeypatch.setattr(httpx.Client, "post", capture)
    config = Settings(
        provider="demo",
        workspace=tmp_path,
        phoenix_enabled=True,
        phoenix_capture_content=True,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'telemetry.db').as_posix()}",
        api_bearer_token=SecretStr("PRIVATE-ACCESS-KEY"),
        compaction_enabled=False,
    )
    app = await build_container(config)
    try:
        result = await app.service.start(
            "/echo hello PRIVATE-ACCESS-KEY", model="demo", instructions="demo"
        )
        assert "PRIVATE-ACCESS-KEY" in result.state.output
    finally:
        await app.close()
    assert b"PRIVATE-ACCESS-KEY" not in b"".join(batches)
    calls = [
        (span.name, {a.key: a.value.string_value for a in span.attributes})
        for batch in batches
        for resource in ExportTraceServiceRequest.FromString(batch).resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]
    llms = [attrs for name, attrs in calls if name == "agent.model.generate"]
    assert len(llms) == 2
    assert len(llms[0]["input.value"]) > 256
    assert json.loads(llms[0]["input.value"])["tools"]
    assert json.loads(llms[0]["output.value"])["tool_calls"][0]["name"] == "echo"
    tool = next(attrs for name, attrs in calls if name == "agent.tool.execute")
    assert json.loads(tool["input.value"]) == {"text": "hello [REDACTED]"}
    assert tool["output.value"] == "hello [REDACTED]"
    assert "hello [REDACTED]" in json.loads(llms[1]["output.value"])["final_text"]
    assert all(
        "input.value" not in a
        for n, a in calls
        if n not in {"agent.model.generate", "agent.tool.execute"}
    )
