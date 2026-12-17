from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.trace import SpanContext, TraceFlags
from pydantic import SecretStr

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.observability.api_capture import ApiCaptureStore, api_capture_scope
from my_agent.observability.content import ContentEncoder
from my_agent.observability.http_capture import capture_async_client
from my_agent.observability.phoenix_http import HTTP_SPAN, HttpJournal
from scripts.phoenix_http import compare, fingerprint


def test_backfill_verification_separates_changed_redaction_from_data_errors() -> None:
    encoder = ContentEncoder([])
    old = {"input.value": "?token=private", "http.attempt": 1}
    masked = {**old, "input.value": "?token=[REDACTED]"}
    expected = ("trace", "parent", fingerprint(masked))
    row = {"context": {"trace_id": "trace"}, "parent_id": "parent", "attributes": old}
    assert compare(row, expected, encoder) == "redaction_difference"
    assert old["input.value"] == "?token=private"
    assert compare({**row, "attributes": masked}, expected, encoder) == "verified"
    assert compare({**row, "parent_id": "other"}, expected, encoder) == "mismatched"
    assert (
        compare({**row, "attributes": {**old, "http.attempt": 2}}, expected, encoder)
        == "mismatched"
    )
    assert (
        compare({**row, "attributes": {"input.value": "other"}}, expected, encoder) == "mismatched"
    )


def test_wire_redaction_preserves_noncredential_fields_and_sse_framing() -> None:
    encoder = ContentEncoder([])
    frame = (
        b'data: {"accessToken":"private","other":"public","max_tokens":64,'
        b'"clientSecret":"private","token_count":1}\r\n\r\n'
    )
    assert encoder.wire(frame) == frame.replace(b"private", b"[REDACTED]")
    assert b"private" not in encoder.wire(b"https://example.test/?key=private&v=1")
    assert "private" not in encoder.headers({"location": "https://example.test/?token=private"})
    assert b"private" not in encoder.wire(b'{"x_api_key":"private"}')
    assert encoder.wire(b"?key=...&page_token=") == b"?key=...&page_token="
    data = json.dumps({"text": 'href="https://example.test/?v=1&token=private"'}).encode()
    assert json.loads(encoder.wire(data))["text"].endswith('&token=[REDACTED]"')


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_sdk_retries_are_children_of_one_model_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    requests: list[bytes] = []
    batches: list[bytes] = []
    key = "NEVER-EXPOSE-THIS-KEY"

    def vendor(request: httpx.Request) -> httpx.Response:
        requests.append(request.content)
        if len(requests) == 1:
            return httpx.Response(
                500, json={"error": {"message": key}}, headers={"retry-after-ms": "1"}
            )
        return httpx.Response(
            200,
            json={
                "id": "chat-id",
                "object": "chat.completion",
                "model": "demo",
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "ok"},
                    }
                ],
                "vendor_extra": "HTTP-ONLY-RESPONSE",
            },
            headers={"x-request-id": "second", "set-cookie": "session=top-secret"},
        )

    def post(client: httpx.Client, url: str, *, content: bytes, **kwargs: Any) -> httpx.Response:
        batches.append(content)
        return httpx.Response(200, request=httpx.Request("POST", client.base_url.join(url)))

    monkeypatch.setattr(httpx.Client, "post", post)
    monkeypatch.setattr(
        "my_agent.models.providers.compatible.capture_async_client",
        lambda store, **kwargs: capture_async_client(
            store,
            transport=httpx.MockTransport(vendor),
            **kwargs,
        ),
    )
    app = await build_container(
        Settings(
            provider="compatible",
            compatible_base_url="https://model.test/v1",
            compatible_api_key=SecretStr(key),
            model="demo",
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
            api_capture_directory=tmp_path / "archive",
            phoenix_enabled=True,
            phoenix_capture_content=True,
            phoenix_capture_http=enabled,
            compaction_enabled=False,
            model_context_window_tokens=65_536,
        )
    )
    try:
        result = await app.service.start("HTTP retry", model="demo", instructions="test")
        assert result.state.output == "ok"
    finally:
        await app.close()
    assert len(requests) == 2
    spans = [
        s
        for batch in batches
        for res in ExportTraceServiceRequest.FromString(batch).resource_spans
        for scope in res.scope_spans
        for s in scope.spans
    ]
    attempts = [s for s in spans if s.name == HTTP_SPAN]
    if not enabled:
        assert not attempts
        return
    assert len(attempts) == 2
    (model,) = [s for s in spans if s.name == "agent.model.generate"]
    assert all(s.parent_span_id == model.span_id and s.trace_id == model.trace_id for s in attempts)
    attrs = [{a.key: a.value for a in span.attributes} for span in attempts]
    assert [a["http.attempt"].int_value for a in attrs] == [1, 2]
    assert [a["http.response.status_code"].int_value for a in attrs] == [500, 200]
    assert [a["http.gateway_attempt"].int_value for a in attrs] == [1, 1]
    assert attrs[1]["http.sdk_retry_count"].int_value == 1
    assert [a["input.value"].string_value.encode() for a in attrs] == requests
    assert json.loads(attrs[1]["output.value"].string_value)["vendor_extra"] == "HTTP-ONLY-RESPONSE"
    assert json.loads(attrs[1]["http.response.headers"].string_value)["x-request-id"] == "second"
    assert all(x not in b"".join(batches) for x in (key.encode(), b"top-secret"))


def test_partial_streams_are_not_misreported_or_mixed_across_runs(tmp_path: Path) -> None:
    store = ApiCaptureStore(tmp_path)
    raw = b'data: {"delta": "foo"}\r\n\r\ndata: [DONE]\r\n\r\n'
    for run, purpose, attempt in [
        ("other", "model", 1),
        ("run", "tool", 1),
        ("run", "model", 1),
        ("run", "model", 2),
    ]:
        with api_capture_scope(
            run_id=run, model_call_id="id", purpose=purpose, gateway_attempt=attempt
        ):
            writer = store.begin(
                method="POST",
                url="https://example.test/?api_key=HIDDEN",
                provider="mock",
                headers={"Authorization": "Bearer HIDDEN"},
                body=b'{"x":  123}',
            )
            writer.headers(200, {"content-type": "text/event-stream"})
            writer.received(raw[:15])
            if attempt == 2:
                writer.received(raw[15:])
            writer.finish("completed" if attempt == 2 else "read_failed")
    store.close()
    journal = HttpJournal(tmp_path, ContentEncoder([]))
    parent = SpanContext(1, 2, False, TraceFlags(1))
    with closing(journal.attempts(parent, "run", "id")) as stream:
        first = next(stream)
        # A stalled export must not pin the WAL while another call writes chunks.
        with closing(sqlite3.connect(journal.path, timeout=0.1)) as db:
            db.execute("PRAGMA user_version=1")
            assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        second = next(stream)
        assert next(stream, None) is None
    assert first.attributes["output.value"] == raw[:15].decode()
    assert first.attributes["http.response.complete"] is False and not first.status.is_ok
    assert second.attributes["output.value"] == raw.decode() and second.status.is_ok
    assert second.attributes["input.value"] == '{"x":  123}'
    assert second.attributes["http.gateway_attempt"] == 2
    assert first.context != second.context
    assert "HIDDEN" not in str(second.attributes)
    assert [x.context for x in journal.attempts(parent, "run", "id")] == [
        first.context,
        second.context,
    ]
