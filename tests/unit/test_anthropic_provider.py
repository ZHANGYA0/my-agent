from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from anthropic import AsyncAnthropic
from pydantic import SecretStr

from my_agent.composition.settings import Settings
from my_agent.domain.models import ModelInputItem, ModelRequest, ToolCall, ToolSpec
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.providers.anthropic import (
    ANTHROPIC_DEFAULT_MODEL,
    AnthropicMessagesProvider,
)


class FakeResponse:
    def model_dump(self) -> dict[str, Any]:
        return {
            "id": "message-test",
            "content": [
                {"type": "text", "text": "working"},
                {"type": "tool_use", "id": "toolu-1", "name": "echo", "input": {"text": "hi"}},
            ],
            "usage": {"input_tokens": 11, "output_tokens": 4},
            "stop_reason": "tool_use",
        }


def test_anthropic_output_limit_does_not_execute_partial_tool_calls() -> None:
    class LimitedResponse(FakeResponse):
        def model_dump(self) -> dict[str, Any]:
            result = super().model_dump()
            result["stop_reason"] = "max_tokens"
            return result

    response = AnthropicMessagesProvider()._normalize(LimitedResponse())
    assert response.stop_reason == "output_limit"
    assert response.final_text == "working"
    assert response.tool_calls == []
    assert response.usage.total_tokens == 15
    assert response.provider_metadata["truncated_tool_calls"] is True


class FakeMessages:
    def __init__(self) -> None:
        self.arguments: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> FakeResponse:
        self.arguments = kwargs
        return FakeResponse()

    def stream(self, **kwargs: Any) -> FakeMessageStream:
        self.arguments = kwargs
        return FakeMessageStream()


class _TextStream:
    def __aiter__(self) -> _TextStream:
        self._parts = iter(["work", "ing"])
        return self

    async def __anext__(self) -> str:
        try:
            return next(self._parts)
        except StopIteration as error:
            raise StopAsyncIteration from error


class FakeMessageStream:
    text_stream = _TextStream()

    async def __aenter__(self) -> FakeMessageStream:
        return self

    async def __aexit__(self, *args: object) -> None:
        del args

    async def __aiter__(self) -> AsyncIterator[Any]:
        async for text in self.text_stream:
            yield SimpleNamespace(
                type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=text)
            )

    async def get_final_message(self) -> FakeResponse:
        return FakeResponse()


class FakeClient:
    def __init__(self) -> None:
        self.messages = FakeMessages()


@pytest.mark.asyncio
async def test_anthropic_adapter_round_trips_tool_history() -> None:
    client = FakeClient()
    provider = AnthropicMessagesProvider(client=cast(AsyncAnthropic, cast(object, client)))
    response = await provider.generate(
        ModelRequest(
            model="test-model",
            instructions="base instructions",
            items=[
                ModelInputItem.message("system", "compacted facts"),
                ModelInputItem.message("user", "echo"),
                ModelInputItem.tool_call(
                    ToolCall(call_id="old-call", name="echo", arguments={"text": "old"})
                ),
                ModelInputItem.tool_result("old-call", "echo", "old"),
                ModelInputItem.reasoning("prior chain of thought", item_id="rs_old"),
            ],
            tools=[ToolSpec(name="echo", description="echo", input_schema={"type": "object"})],
        )
    )

    assert response.final_text == "working"
    assert response.tool_calls[0].arguments == {"text": "hi"}
    assert response.usage.total_tokens == 15
    assert client.messages.arguments["system"] == "base instructions\n\ncompacted facts"
    messages = client.messages.arguments["messages"]
    assert messages[1]["content"][0]["type"] == "tool_use"
    assert messages[2]["content"][0]["type"] == "tool_result"
    assert len(messages) == 3
    assert client.messages.arguments["tools"][0]["input_schema"] == {"type": "object"}
    assert provider.capabilities.streaming is True
    assert provider.capabilities.tool_calling is True
    assert provider.capabilities.reasoning_effort is False
    assert provider.capabilities.prompt_caching is False


def test_anthropic_settings_use_secret_and_default_model() -> None:
    settings = Settings(
        provider="anthropic",
        model=None,
        anthropic_api_key=SecretStr("test-key"),
    )

    assert settings.resolved_model == ANTHROPIC_DEFAULT_MODEL
    assert "test-key" not in repr(settings)


@pytest.mark.asyncio
async def test_anthropic_adapter_normalizes_text_stream() -> None:
    client = FakeClient()
    provider = AnthropicMessagesProvider(client=cast(AsyncAnthropic, cast(object, client)))
    events = [
        event
        async for event in provider.stream(
            ModelRequest(model="test", instructions="safe", items=[])
        )
    ]

    assert [event.delta for event in events[:-1]] == ["work", "ing"]
    assert events[-1].response is not None
    assert events[-1].response.final_text == "working"


@pytest.mark.asyncio
async def test_anthropic_buffered_tool_arguments_extend_idle_watchdog(monkeypatch) -> None:
    class SlowToolStream(FakeMessageStream):
        async def __aiter__(self) -> AsyncIterator[Any]:
            for _ in range(16):
                await asyncio.sleep(0.01)
                yield SimpleNamespace(
                    type="content_block_delta",
                    delta=SimpleNamespace(type="input_json_delta", partial_json="{"),
                )

    client = FakeClient()
    monkeypatch.setattr(client.messages, "stream", lambda **_kwargs: SlowToolStream())
    provider = AnthropicMessagesProvider(client=cast(AsyncAnthropic, cast(object, client)))
    gateway = ModelGateway(provider, ModelGatewayOptions(timeout_seconds=0.08, max_attempts=1))
    events = [
        event
        async for event in gateway.stream(ModelRequest(model="test", instructions="safe", items=[]))
    ]
    assert events[-1].response is not None
    assert events[-1].response.tool_calls[0].arguments == {"text": "hi"}
    assert (
        events[-1].response.provider_metadata["gateway_attempts"][0]["adapter_frame_counts"]["tool"]
        == 16
    )
