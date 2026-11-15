from __future__ import annotations

import asyncio
import base64
import gzip
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from openai import AsyncOpenAI

from my_agent.domain.models import ModelRequest
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.providers.deepseek import DeepSeekResponsesProvider
from my_agent.observability.api_capture import (
    ApiCaptureStore,
    CredentialFieldFilter,
    SecretFilter,
    StreamSecretFilter,
    api_capture_scope,
)
from my_agent.observability.http_capture import capture_async_client, capture_sync_client


def full_body(store: ApiCaptureStore, identifier: str, direction: str) -> bytes:
    offset = 0
    parts = []
    while True:
        page = store.read(identifier, direction, offset=offset, limit=19)
        parts.append(base64.b64decode(page["content_base64"]))
        if not page["has_more"]:
            return b"".join(parts)
        offset = page["next_offset_bytes"]


@pytest.mark.parametrize("secret", ["sk-test-123456789", "aaaa", 'a"b\\c🙂'])
def test_stream_secret_split_at_every_boundary(secret: str) -> None:
    for encoded in [
        secret.encode(),
        json.dumps(secret)[1:-1].encode(),
        base64.b64encode(secret.encode()),
    ]:
        original = b"before " + encoded + b" after"
        for split in range(len(original) + 1):
            redactor = StreamSecretFilter(SecretFilter([secret]))
            actual = redactor.feed(original[:split]) + redactor.feed(original[split:])
            actual += redactor.feed(b"", final=True)
            assert encoded not in actual
            assert actual == b"before [REDACTED] after"


def test_unconfigured_credential_fields_are_masked_across_every_chunk_boundary() -> None:
    raw = b'data: {"api_key":"unknown-new-key","text":"ordinary value","password":"p\\"word"}\n\n'
    expected = b'data: {"api_key":"[REDACTED]","text":"ordinary value","password":"[REDACTED]"}\n\n'
    for split in range(len(raw) + 1):
        filter_ = CredentialFieldFilter(SecretFilter([]))
        assert filter_.feed(raw[:split]) + filter_.feed(raw[split:], final=True) == expected
    schema = b'{"properties":{"api_key":{"type":"string"}},"data":["first","second"]}'
    filter_ = CredentialFieldFilter(SecretFilter([]))
    assert b"".join(filter_.feed(bytes([char])) for char in schema) == schema


@pytest.mark.asyncio
async def test_non_secret_headers_must_not_poison_body_redaction(tmp_path: Path) -> None:
    store = ApiCaptureStore(tmp_path)
    original = b'{"parallel_tool_calls":true,"max_output_tokens":100,"ordinary":"true"}'
    async with capture_async_client(
        store,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                content=original,
                headers={
                    "Access-Control-Allow-Credentials": "true",
                    "X-Ratelimit-Remaining-Tokens": "100",
                },
            ),
        ),
    ) as client:
        response = await client.get("https://model.test")
    row = store.list()["items"][0]
    assert response.content == full_body(store, row["id"], "response") == original
    assert row["response_headers"]["access-control-allow-credentials"] == "true"
    assert row["response_headers"]["x-ratelimit-remaining-tokens"] == "100"
    assert row["omitted_response_header_names"] == []
    store.close()


def response_payload(text: str = "done") -> dict[str, Any]:
    return {
        "id": "resp-test",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": "deepseek-flash",
        "output": [
            {
                "type": "message",
                "id": "msg-test",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 7,
            "output_tokens": 1,
            "total_tokens": 8,
            "input_tokens_details": {"cached_tokens": 4},
        },
        "unmodeled_vendor_fact": "preserved verbatim",
    }


@pytest.mark.asyncio
async def test_real_sdk_http_retry_and_actual_alias_are_archived(tmp_path: Path) -> None:
    secret = "CAPTURE_TEST_CREDENTIAL"
    store = ApiCaptureStore(tmp_path, secrets=[secret])
    received: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(request.content)
        if len(received) == 1:
            return httpx.Response(
                500, json={"error": {"message": secret}}, headers={"x-request-id": "failed-request"}
            )
        return httpx.Response(200, json=response_payload(), headers={"x-request-id": "ok-request"})

    async with capture_async_client(
        store, provider="deepseek", transport=httpx.MockTransport(handler)
    ) as http:
        async with AsyncOpenAI(
            api_key=secret, base_url="https://model.test", http_client=http, max_retries=1
        ) as sdk:
            provider = DeepSeekResponsesProvider(secret, client=sdk)
            with api_capture_scope(
                conversation_id=str(uuid4()), purpose="model", model_call_id="logical"
            ):
                result = await ModelGateway(provider).generate(
                    ModelRequest(model="deepseek-v4.1-flash", instructions="hello", items=[])
                )
    assert result.final_text == "done"
    rows = store.list()["items"]
    assert len(rows) == 2
    assert [row["status_code"] for row in rows] == [500, 200]
    assert all(row["gateway_attempt"] == 1 for row in rows)
    assert rows[1]["request_headers"]["x-stainless-retry-count"] == "1"
    for index, row in enumerate(rows):
        saved = full_body(store, row["id"], "request")
        assert saved == received[index]
        assert json.loads(saved)["model"] == "deepseek-flash"
        assert "authorization" not in row["request_headers"]
    assert secret.encode() not in full_body(store, rows[0]["id"], "response")
    assert b"unmodeled_vendor_fact" in full_body(store, rows[1]["id"], "response")
    assert b"cached_tokens" in full_body(store, rows[1]["id"], "response")
    store.close()
    assert secret.encode() not in (tmp_path / "exchanges.sqlite3").read_bytes()


class BreakingStream(httpx.AsyncByteStream):
    def __init__(self, parts: list[bytes], *, pause: bool = False) -> None:
        self.parts, self.pause = parts, pause

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            yield part
        if self.pause:
            await asyncio.Event().wait()
        raise httpx.ReadError("connection dropped")


@pytest.mark.asyncio
async def test_partial_stream_is_durable_before_failure_and_credentials_are_removed(
    tmp_path: Path,
) -> None:
    secret = "secret-value-not-for-disk"
    store = ApiCaptureStore(tmp_path)
    text = b'data: {"delta":"before ' + secret.encode() + b' after"}\n\n'
    parts = [text[index : index + 7] for index in range(0, len(text), 7)]
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            stream=BreakingStream(parts),
            headers={"content-type": "text/event-stream"},
        )
    )
    async with capture_async_client(store, transport=transport) as client:
        with pytest.raises(httpx.ReadError):
            async with client.stream(
                "POST",
                "https://model.test/responses",
                headers={"Authorization": "Bearer " + secret},
                json={"x": 1},
            ) as response:
                async for _ in response.aiter_bytes():
                    other_process = ApiCaptureStore(tmp_path)
                    assert len(other_process.list()["items"]) == 1
                    other_process.close()
    row = store.list()["items"][0]
    assert row["state"] == "read_failed" and not row["response_complete"]
    assert full_body(store, row["id"], "response") == text.replace(secret.encode(), b"[REDACTED]")
    store.close()
    assert secret.encode() not in (tmp_path / "exchanges.sqlite3").read_bytes()


@pytest.mark.asyncio
async def test_gateway_retries_have_separate_attempts_and_keep_cancelled_body(
    tmp_path: Path,
) -> None:
    store = ApiCaptureStore(tmp_path)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, stream=BreakingStream([b"partial-reasoning"], pause=True))
        return httpx.Response(200, json=response_payload())

    async with capture_async_client(store, transport=httpx.MockTransport(handler)) as client:

        class Provider:
            name = "http-test"

            async def generate(self, request: ModelRequest):
                from my_agent.domain.models import ModelResponse

                response = await client.post(
                    "https://model.test/responses", json={"model": request.model}
                )
                return ModelResponse(final_text=response.text)

        gateway = ModelGateway(
            Provider(),
            ModelGatewayOptions(
                max_attempts=2,
                timeout_seconds=0.08,
                initial_backoff_seconds=0,
            ),
        )
        result = await gateway.generate(ModelRequest(model="test", instructions="", items=[]))
    assert result.final_text
    rows = store.list()["items"]
    assert [row["gateway_attempt"] for row in rows] == [1, 2]
    assert rows[0]["state"] == "cancelled"
    assert full_body(store, rows[0]["id"], "response") == b"partial-reasoning"
    assert rows[1]["response_complete"]
    store.close()


@pytest.mark.asyncio
async def test_send_failure_empty_response_and_early_close_are_distinct(tmp_path: Path) -> None:
    store = ApiCaptureStore(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/failed":
            raise httpx.ConnectError("unreachable")
        if request.url.path == "/empty":
            return httpx.Response(204)
        return httpx.Response(200, stream=BreakingStream([b"one", b"two"]))

    async with capture_async_client(store, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get("https://model.test/failed")
        await client.get("https://model.test/empty")
        async with client.stream("GET", "https://model.test/close") as response:
            await anext(response.aiter_bytes())
    rows = store.list()["items"]
    assert rows[0]["state"] == "send_failed" and rows[0]["status_code"] is None
    assert rows[1]["response_complete"] and rows[1]["response_bytes"] == 0
    assert rows[2]["state"] in {"closed_early", "read_failed"}
    assert not rows[2]["response_complete"]
    store.close()


def test_sync_auxiliary_thread_context_and_header_query_secrets(tmp_path: Path) -> None:
    store = ApiCaptureStore(tmp_path)
    with capture_sync_client(
        store,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"text": "transcript"},
                headers={"Set-Cookie": "session=hidden", "x-request-id": "id"},
            )
        ),
    ) as client:
        with api_capture_scope(
            purpose="tool", tool_call_id="audio-call", conversation_id="conversation"
        ):
            client.post(
                "https://model.test/path?api_key=hidden-query&normal=a%20b",
                json={"api_key": "hidden-body", "data": "useful"},
            )
    row = store.list()["items"][0]
    assert row["tool_call_id"] == "audio-call"
    assert "hidden-query" not in row["url"]
    assert "set-cookie" not in row["response_headers"]
    assert b"hidden-body" not in full_body(store, row["id"], "request")
    assert b"useful" in full_body(store, row["id"], "request")
    store.close()


@pytest.mark.asyncio
async def test_gzip_is_captured_decoded_without_changing_client_bytes(tmp_path: Path) -> None:
    store = ApiCaptureStore(tmp_path)
    raw = "完整正文🙂".encode()

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield gzip.compress(raw)

    async with capture_async_client(
        store,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, stream=Stream(), headers={"content-encoding": "gzip"}
            )
        ),
    ) as client:
        response = await client.get("https://model.test")
    row = store.list()["items"][0]
    assert response.content == full_body(store, row["id"], "response") == raw
    store.close()


def test_unfinished_exchange_survives_reopen_and_paging_is_lossless(tmp_path: Path) -> None:
    store = ApiCaptureStore(tmp_path)
    writer = store.begin(
        method="POST", url="https://model.test", headers={}, body=b"request", provider="test"
    )
    original = ("🙂nuclear energy\n" * 100).encode()
    writer.received(original)
    store.close()
    reopened = ApiCaptureStore(tmp_path)
    row = reopened.list()["items"][0]
    assert row["state"] == "started" and not row["response_complete"]
    assert full_body(reopened, row["id"], "response") == original
    assert reopened.list(limit=1)["has_more"] is False
    reopened.close()


@pytest.mark.asyncio
async def test_capture_failure_does_not_repeat_or_break_external_action(
    tmp_path: Path, caplog
) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("fixture", encoding="utf-8")
    store = ApiCaptureStore(blocked)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, text="action completed")

    async with capture_async_client(store, transport=httpx.MockTransport(handler)) as client:
        response = await client.post("https://model.test")
    assert calls == 1 and response.text == "action completed"
    assert store.capture_errors and "API capture failed" in caplog.text


@pytest.mark.asyncio
async def test_real_deepseek_sdk_buffered_reasoning_survives_gateway_timeout(
    tmp_path: Path,
) -> None:
    store = ApiCaptureStore(tmp_path)
    calls = 0

    def sse(kind: str, **fields: Any) -> bytes:
        return (
            "event: " + kind + "\ndata: " + json.dumps({"type": kind, **fields}) + "\n\n"
        ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        created = sse("response.created", response=response_payload(), sequence_number=0)
        if calls == 1:
            delta = sse(
                "response.reasoning_summary_text.delta",
                delta="buffered-before-timeout",
                item_id="rs",
                output_index=0,
                summary_index=0,
                sequence_number=1,
            )
            stream = BreakingStream([created, delta], pause=True)
        else:
            stream = httpx.ByteStream(
                created + sse("response.completed", response=response_payload(), sequence_number=2)
            )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async with capture_async_client(
        store, provider="deepseek", transport=httpx.MockTransport(handler)
    ) as http:
        async with AsyncOpenAI(
            api_key="test-credential",
            base_url="https://model.test",
            http_client=http,
            max_retries=0,
        ) as client:
            gateway = ModelGateway(
                DeepSeekResponsesProvider("test-credential", client=client),
                ModelGatewayOptions(
                    timeout_seconds=0.25,
                    max_attempts=2,
                    initial_backoff_seconds=0,
                    transactional_stream=True,
                ),
            )
            events = [
                event
                async for event in gateway.stream(
                    ModelRequest(
                        model="deepseek-v4.1-flash",
                        instructions="",
                        items=[],
                    )
                )
            ]
    assert events[-1].response.final_text == "done"
    assert all("buffered-before-timeout" not in (event.delta or "") for event in events)
    rows = store.list()["items"]
    assert [row["gateway_attempt"] for row in rows] == [1, 2]
    assert rows[0]["state"] == "cancelled"
    assert b"buffered-before-timeout" in full_body(store, rows[0]["id"], "response")
    assert b"response.completed" in full_body(store, rows[1]["id"], "response")
    store.close()


@pytest.mark.asyncio
async def test_summary_output_limit_retries_keep_every_raw_response(tmp_path: Path) -> None:
    from my_agent.context.compactor import LLMContextCompactor
    from my_agent.domain.models import ModelInputItem

    store = ApiCaptureStore(tmp_path)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            body = response_payload("partial json")
            body.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
        else:
            body = response_payload(json.dumps({"goal": "remember", "important_facts": ["fact"]}))
        return httpx.Response(200, json=body)

    async with capture_async_client(store, transport=httpx.MockTransport(handler)) as http:
        async with AsyncOpenAI(
            api_key="test-credential", base_url="https://model.test", http_client=http
        ) as client:
            compactor = LLMContextCompactor(
                DeepSeekResponsesProvider("test-credential", client=client),
                "deepseek-flash",
                max_output_tokens=64,
                max_retry_output_tokens=128,
            )
            with api_capture_scope(purpose="summary"):
                result = await compactor.compact([ModelInputItem.message("user", "remember")])
    assert result.summary["goal"] == "remember"
    rows = store.list()["items"]
    assert [row["summary_output_cap"] for row in rows] == [64, 128]
    assert [row["summary_attempt"] for row in rows] == [1, 2]
    assert b'"status":"incomplete"' in full_body(store, rows[0]["id"], "response")
    assert b"partial json" in full_body(store, rows[0]["id"], "response")
    store.close()


def test_actual_ark_auxiliary_audio_and_image_api_bodies_are_captured(tmp_path: Path) -> None:
    from arkruntime import Ark
    from PIL import Image

    from my_agent.tools.builtin.audio import TranscribeAudioTool
    from my_agent.tools.builtin.vision import AnalyzeImageTool
    from my_agent.tools.protocol import ToolExecutionContext

    store = ApiCaptureStore(tmp_path / "capture")
    (tmp_path / "sample.wav").write_bytes(b"test-audio-fixture")
    Image.new("RGB", (8, 8), "white").save(tmp_path / "sample.png")
    with capture_sync_client(
        store,
        provider="volcengine-auxiliary",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=response_payload("observed text"))
        ),
    ) as http:
        sdk = Ark(
            api_key="auxiliary-test-credential", base_url="https://model.test", http_client=http
        )
        context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
        with api_capture_scope(purpose="tool", tool_call_id="audio"):
            result = TranscribeAudioTool("unused", client=sdk)._execute_sync(
                {"path": "sample.wav"}, context
            )
            assert result["transcript"] == "observed text"
        with api_capture_scope(purpose="tool", tool_call_id="vision"):
            result = AnalyzeImageTool("unused", client=sdk)._execute_sync(
                {"path": "sample.png", "question": "Read text"},
                context,
            )
            assert result["observations"] == "observed text"
    rows = store.list()["items"]
    assert [row["tool_call_id"] for row in rows] == ["audio", "vision"]
    assert b"input_audio" in full_body(store, rows[0]["id"], "request")
    assert b"data:image/png;base64," in full_body(store, rows[1]["id"], "request")
    assert all(b"vendor_fact" in full_body(store, row["id"], "response") for row in rows)
    store.close()
