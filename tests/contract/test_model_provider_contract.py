from __future__ import annotations

from typing import Any, cast

import pytest
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from my_agent.domain.models import ConversationItem, ModelRequest, ModelResponse, ToolSpec
from my_agent.models.protocol import ModelProvider
from my_agent.models.providers.anthropic import AnthropicMessagesProvider
from my_agent.models.providers.compatible import OpenAICompatibleChatProvider
from my_agent.models.providers.deepseek import DeepSeekResponsesProvider
from my_agent.models.providers.demo import DemoProvider
from my_agent.models.providers.openai import OpenAIResponsesProvider


class FakeResponse:
    output_text = ""

    def model_dump(self) -> dict[str, Any]:
        return {
            "id": "response-1",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call-1",
                    "name": "echo",
                    "arguments": '{"text":"hello"}',
                }
            ],
            "usage": {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
        }


class FakeResponses:
    async def create(self, **kwargs: Any) -> FakeResponse:
        del kwargs
        return FakeResponse()


class FakeOpenAIClient:
    def __init__(self) -> None:
        self.responses = FakeResponses()


class FakeAnthropicResponse:
    def model_dump(self) -> dict[str, Any]:
        return {
            "id": "message-1",
            "content": [
                {"type": "tool_use", "id": "call-1", "name": "echo", "input": {"text": "hello"}}
            ],
            "usage": {"input_tokens": 7, "output_tokens": 3},
            "stop_reason": "tool_use",
        }


class FakeMessages:
    async def create(self, **kwargs: Any) -> FakeAnthropicResponse:
        del kwargs
        return FakeAnthropicResponse()


class FakeAnthropicClient:
    def __init__(self) -> None:
        self.messages = FakeMessages()


class _FakeChatResponse:
    def model_dump(self) -> dict[str, Any]:
        return {
            "id": "chat-1",
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-1",
                                "function": {"name": "echo", "arguments": '{"text":"hello"}'},
                            }
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        }


class FakeChatCompletions:
    async def create(self, **kwargs: Any) -> _FakeChatResponse:
        del kwargs
        return _FakeChatResponse()


class FakeCompatibleClient:
    class _Chat:
        def __init__(self) -> None:
            self.completions = FakeChatCompletions()

    def __init__(self) -> None:
        self.chat = self._Chat()


def request() -> ModelRequest:
    return ModelRequest(
        model="contract-model",
        instructions="contract",
        items=[ConversationItem.message("user", "echo hello")],
        tools=[ToolSpec(name="echo", description="echo", input_schema={"type": "object"})],
    )


async def assert_contract(provider: ModelProvider, expected_name: str) -> None:
    response = await provider.generate(request())

    assert isinstance(response, ModelResponse)
    assert provider.name == expected_name
    assert response.tool_calls[0].call_id == "call-1"
    assert response.tool_calls[0].name == "echo"
    assert response.tool_calls[0].arguments == {"text": "hello"}
    assert response.usage.input_tokens == 7
    assert response.usage.output_tokens == 3
    assert response.usage.total_tokens == 10


@pytest.mark.asyncio
async def test_openai_provider_contract() -> None:
    client = cast(AsyncOpenAI, cast(object, FakeOpenAIClient()))
    await assert_contract(OpenAIResponsesProvider(client), "openai")


@pytest.mark.asyncio
async def test_deepseek_provider_contract() -> None:
    client = cast(AsyncOpenAI, cast(object, FakeOpenAIClient()))
    await assert_contract(DeepSeekResponsesProvider("test-key", client=client), "deepseek")


@pytest.mark.asyncio
async def test_anthropic_provider_contract() -> None:
    client = cast(AsyncAnthropic, cast(object, FakeAnthropicClient()))
    await assert_contract(AnthropicMessagesProvider(client=client), "anthropic")


@pytest.mark.asyncio
async def test_openai_compatible_provider_contract() -> None:
    client = cast(AsyncOpenAI, cast(object, FakeCompatibleClient()))
    provider = OpenAICompatibleChatProvider(base_url="http://127.0.0.1/v1", client=client)
    await assert_contract(provider, "compatible")


@pytest.mark.asyncio
async def test_demo_provider_is_an_explicit_synthetic_contract_substitute() -> None:
    response = await DemoProvider().generate(
        ModelRequest(
            model="synthetic",
            instructions="contract",
            items=[ConversationItem.message("user", "/echo hello")],
            tools=[ToolSpec(name="echo", description="echo", input_schema={"type": "object"})],
        )
    )

    assert isinstance(response, ModelResponse)
    assert response.tool_calls[0].name == "echo"
    assert response.tool_calls[0].arguments == {"text": "hello"}
