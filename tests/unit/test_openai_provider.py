from __future__ import annotations

from typing import Any, cast

import pytest
from openai import AsyncOpenAI

from my_agent.composition.settings import Settings
from my_agent.domain.models import ModelInputItem, ModelRequest, ToolSpec
from my_agent.models.providers.openai import OpenAIResponsesProvider


class FakeResponse:
    output_text = ""

    def model_dump(self) -> dict[str, Any]:
        return {
            "id": "resp-test",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call-test",
                    "name": "echo",
                    "arguments": '{"text":"hello"}',
                }
            ],
            "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        }


class FakeResponses:
    def __init__(self) -> None:
        self.arguments: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> FakeResponse:
        self.arguments = kwargs
        return FakeResponse()

    def stream(self, **kwargs: Any) -> FakeStream:
        self.arguments = kwargs
        return FakeStream()


class FakeDelta:
    type = "response.output_text.delta"

    def __init__(self, delta: str) -> None:
        self.delta = delta


class FakeStreamingResponse(FakeResponse):
    output_text = "hello"


class FakeStream:
    async def __aenter__(self) -> FakeStream:
        return self

    async def __aexit__(self, *args: object) -> None:
        del args

    def __aiter__(self) -> FakeStream:
        self._events = iter([FakeDelta("hel"), FakeDelta("lo")])
        return self

    async def __anext__(self) -> FakeDelta:
        try:
            return next(self._events)
        except StopIteration as error:
            raise StopAsyncIteration from error

    async def get_final_response(self) -> FakeStreamingResponse:
        return FakeStreamingResponse()


class FakeClient:
    def __init__(self) -> None:
        self.responses = FakeResponses()


@pytest.mark.asyncio
async def test_openai_adapter_normalizes_tool_call_without_remote_state() -> None:
    client = FakeClient()
    provider = OpenAIResponsesProvider(cast(AsyncOpenAI, cast(object, client)))
    response = await provider.generate(
        ModelRequest(
            model="test-model",
            instructions="test",
            items=[ModelInputItem.message("user", "echo hello")],
            tools=[
                ToolSpec(
                    name="echo",
                    description="echo",
                    input_schema={"type": "object"},
                )
            ],
        )
    )

    assert response.tool_calls[0].arguments == {"text": "hello"}
    assert response.usage.total_tokens == 15
    assert client.responses.arguments["store"] is False
    assert client.responses.arguments["parallel_tool_calls"] is True
    assert provider.capabilities.streaming is True
    assert provider.capabilities.tool_calling is True
    assert provider.capabilities.reasoning_effort is True
    assert provider.capabilities.prompt_caching is False


def test_openai_adapter_forwards_reasoning_effort_only_when_requested() -> None:
    provider = OpenAIResponsesProvider(cast(AsyncOpenAI, cast(object, FakeClient())))

    plain = provider._request_arguments(ModelRequest(model="test", instructions="safe", items=[]))
    reasoned = provider._request_arguments(
        ModelRequest(model="test", instructions="safe", items=[], reasoning_effort="low")
    )

    assert "reasoning" not in plain
    assert reasoned["reasoning"] == {"effort": "low"}


def test_openai_adapter_forwards_json_object_only_when_requested() -> None:
    provider = OpenAIResponsesProvider(cast(AsyncOpenAI, cast(object, FakeClient())))

    plain = provider._request_arguments(ModelRequest(model="test", instructions="safe", items=[]))
    structured = provider._request_arguments(
        ModelRequest(
            model="test",
            instructions="return JSON",
            items=[],
            output_format="json_object",
        )
    )

    assert "text" not in plain
    assert structured["text"] == {"format": {"type": "json_object"}}


def test_openai_key_is_loaded_as_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    settings = Settings(provider="openai", model=None)

    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "test-openai-key"
    assert "test-openai-key" not in repr(settings)


@pytest.mark.asyncio
async def test_openai_adapter_normalizes_stream_without_sdk_types() -> None:
    client = FakeClient()
    provider = OpenAIResponsesProvider(cast(AsyncOpenAI, cast(object, client)))
    events = [
        event
        async for event in provider.stream(
            ModelRequest(model="test", instructions="safe", items=[])
        )
    ]

    assert [event.delta for event in events[:-1]] == ["hel", "lo"]
    assert events[-1].response is not None
    assert events[-1].response.final_text == "hello"
    assert client.responses.arguments["store"] is False
