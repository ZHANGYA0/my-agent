from __future__ import annotations

from typing import Any, cast

import pytest
from openai import AsyncOpenAI

from my_agent.domain.models import ModelRequest, ModelStreamEvent
from my_agent.models.errors import ModelProviderError
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.providers.deepseek import (
    DEEPSEEK_DEFAULT_MODEL,
    DeepSeekResponsesProvider,
    deepseek_model_profile,
    normalize_deepseek_model,
)


class _InspectableDeepSeekProvider(DeepSeekResponsesProvider):
    def request_arguments(self, request: ModelRequest) -> dict[str, object]:
        return self._request_arguments(request)


def test_v41_flash_alias_uses_official_api_model_id_and_profile() -> None:
    assert DEEPSEEK_DEFAULT_MODEL == "deepseek-flash"
    assert normalize_deepseek_model("deepseek-v4.1-flash") == "deepseek-flash"
    assert normalize_deepseek_model("deepseek-v4-pro") == "deepseek-v4-pro"

    profile = deepseek_model_profile("deepseek-v4.1-flash")
    assert profile is not None
    assert profile.context_window_tokens == 1_048_576
    assert profile.max_output_tokens == 393_216
    assert profile.supports_image_input


def test_v41_flash_alias_is_normalized_at_provider_boundary() -> None:
    provider = _InspectableDeepSeekProvider(
        "unused", client=cast(AsyncOpenAI, cast(object, _Client()))
    )
    arguments = provider.request_arguments(
        ModelRequest(model="deepseek-v4.1-flash", instructions="test", items=[])
    )

    assert arguments["model"] == "deepseek-flash"


class ReadError(RuntimeError):
    pass


class _Delta:
    def __init__(self, kind: str, text: str) -> None:
        self.type = kind
        self.delta = text


class _Response:
    output_text = "done"

    def model_dump(self) -> dict[str, Any]:
        return {"id": "test", "output": [], "usage": {}}


class _Stream:
    def __init__(self, attempt: int, *, fail_after_text: bool = False) -> None:
        self.attempt = attempt
        self.fail_after_text = fail_after_text

    async def __aenter__(self) -> _Stream:
        return self

    async def __aexit__(self, *args: object) -> None:
        del args

    def __aiter__(self) -> _Stream:
        if self.attempt == 1:
            self.events: list[object] = [
                _Delta("response.reasoning_text.delta", "abandoned"),
                *([_Delta("response.output_text.delta", "partial")]
                  if self.fail_after_text else []),
                ReadError("wire dropped"),
            ]
        else:
            self.events = [
                _Delta("response.reasoning_text.delta", "new"),
                _Delta("response.output_text.delta", "done"),
            ]
        return self

    async def __anext__(self) -> object:
        if not self.events:
            raise StopAsyncIteration
        event = self.events.pop(0)
        if isinstance(event, Exception):
            raise event
        return event

    async def get_final_response(self) -> _Response:
        return _Response()


class _Responses:
    def __init__(self, *, fail_after_text: bool = False) -> None:
        self.attempts = 0
        self.fail_after_text = fail_after_text

    def stream(self, **kwargs: Any) -> _Stream:
        del kwargs
        self.attempts += 1
        return _Stream(self.attempts, fail_after_text=self.fail_after_text)


class _Client:
    def __init__(self, *, fail_after_text: bool = False) -> None:
        self.responses = _Responses(fail_after_text=fail_after_text)


@pytest.mark.asyncio
async def test_deepseek_retries_read_error_before_visible_output() -> None:
    client = _Client()
    provider = DeepSeekResponsesProvider(
        "unused", client=cast(AsyncOpenAI, cast(object, client))
    )

    async def no_wait(delay: float) -> None:
        del delay

    gateway = ModelGateway(
        provider, ModelGatewayOptions(max_attempts=2), sleep=no_wait
    )
    events = [
        event async for event in gateway.stream(
            ModelRequest(model="deepseek-v4-pro", instructions="test", items=[])
        )
    ]

    assert client.responses.attempts == 2
    assert [(event.type, event.delta) for event in events[:-1]] == [
        ("reasoning_delta", "new"), ("text_delta", "done")
    ]
    assert events[-1].response is not None
    assert events[-1].response.final_text == "done"


@pytest.mark.asyncio
async def test_deepseek_does_not_replay_after_visible_text() -> None:
    client = _Client(fail_after_text=True)
    gateway = ModelGateway(
        DeepSeekResponsesProvider("unused", client=cast(AsyncOpenAI, cast(object, client))),
        ModelGatewayOptions(max_attempts=2),
    )
    received: list[ModelStreamEvent] = []
    with pytest.raises(ModelProviderError, match="ReadError"):
        async for event in gateway.stream(
            ModelRequest(model="deepseek-v4-pro", instructions="test", items=[])
        ):
            received.append(event)
    assert client.responses.attempts == 1
    assert any(event.type == "text_delta" for event in received)
