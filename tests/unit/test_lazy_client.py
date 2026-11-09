from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from my_agent.domain.models import ModelInputItem, ModelRequest
from my_agent.models.lazy_client import LazyClient
from my_agent.models.providers.deepseek import DEEPSEEK_BASE_URL, DeepSeekResponsesProvider
from my_agent.observability.api_capture import ApiCaptureStore
from my_agent.observability.http_capture import capture_async_client


def test_client_factory_is_lazy_and_published_once_across_threads() -> None:
    calls: list[object] = []
    target = SimpleNamespace(responses=object())

    def create() -> object:
        calls.append(target)
        return target

    client = LazyClient(create)
    assert calls == []
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: client.responses, range(20)))
    assert all(item is target.responses for item in results)
    assert calls == [target]


def test_failed_client_construction_can_be_retried() -> None:
    calls = 0

    def create() -> object:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("construction failed")
        return SimpleNamespace(responses="ready")

    client = LazyClient(create)
    with pytest.raises(RuntimeError, match="construction failed"):
        _ = client.responses
    assert client.responses == "ready"
    assert calls == 2


@pytest.mark.asyncio
async def test_lazy_provider_preserves_endpoint_retry_options_and_capture_lifecycle(
    tmp_path: Path,
) -> None:
    capture = ApiCaptureStore(tmp_path)
    provider = DeepSeekResponsesProvider("offline-fixture", api_capture=capture, max_retries=0)
    assert capture.clients == []
    assert provider.capabilities.streaming
    client = cast(Any, provider)._client
    try:
        assert str(client.base_url).rstrip("/") == DEEPSEEK_BASE_URL
        assert client.max_retries == 0
        assert len(capture.clients) == 1
        assert str(client.base_url).rstrip("/") == DEEPSEEK_BASE_URL
        assert len(capture.clients) == 1
    finally:
        for http in capture.clients:
            await http.aclose()
        capture.close()


@pytest.mark.asyncio
async def test_first_lazy_sdk_requests_keep_model_aliases_and_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    capture = ApiCaptureStore(tmp_path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "id": "response-fixture",
                "object": "response",
                "created_at": 0,
                "status": "completed",
                "model": "deepseek-flash",
                    "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                "output": [
                    {
                        "type": "message",
                        "id": "message-fixture",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "ready", "annotations": []}],
                    }
                ],
            },
        )

    def make_http(*_args: Any, **_kwargs: Any) -> httpx.AsyncClient:
        return capture_async_client(
            capture, provider="deepseek", transport=httpx.MockTransport(handler)
        )

    monkeypatch.setattr("my_agent.models.providers.openai.capture_async_client", make_http)
    provider = DeepSeekResponsesProvider("offline-fixture", api_capture=capture, max_retries=0)
    request = ModelRequest(
        model="deepseek-v4.1-flash",
        instructions="fixture",
        items=[ModelInputItem.message("user", "hi")],
    )
    assert capture.clients == []
    try:
        for _ in range(2):
            response = await provider.generate(request)
            assert response.final_text == "ready"
        assert len(capture.clients) == 1
        assert len(requests) == 2
        assert all(json.loads(r.content)["model"] == "deepseek-flash" for r in requests)
        assert len(capture.list()["items"]) == 2
    finally:
        for http in capture.clients:
            await http.aclose()
        capture.close()
