from __future__ import annotations

from typing import Any, cast

from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from my_agent.domain.models import ModelRequest, ToolSpec
from my_agent.models.providers.anthropic import AnthropicMessagesProvider
from my_agent.models.providers.compatible import OpenAICompatibleChatProvider
from my_agent.models.providers.openai import OpenAIResponsesProvider


class _InspectableOpenAIProvider(OpenAIResponsesProvider):
    def request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        return self._request_arguments(request)


class _InspectableCompatibleProvider(OpenAICompatibleChatProvider):
    def request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        return self._request_arguments(request)


class _InspectableAnthropicProvider(AnthropicMessagesProvider):
    def request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        return self._request_arguments(request)


def test_provider_adapters_send_protocol_tool_choice_none_with_tools_present() -> None:
    request = ModelRequest(
        model="test",
        instructions="finish",
        items=[],
        tools=[ToolSpec(name="echo", description="echo", input_schema={"type": "object"})],
        tool_choice="none",
    )
    client = cast(AsyncOpenAI, object())
    anthropic_client = cast(AsyncAnthropic, object())

    responses = _InspectableOpenAIProvider(client).request_arguments(request)
    compatible = _InspectableCompatibleProvider(
        base_url="https://example.test", client=client
    ).request_arguments(request)
    anthropic = _InspectableAnthropicProvider(client=anthropic_client).request_arguments(request)

    assert responses["tool_choice"] == "none"
    assert responses["tools"]
    assert compatible["tool_choice"] == "none"
    assert compatible["tools"]
    assert anthropic["tool_choice"] == {"type": "none"}
    assert anthropic["tools"]


def test_responses_adapter_sends_none_even_when_final_turn_has_no_tools() -> None:
    request = ModelRequest(
        model="test", instructions="finish", items=[], tools=[], tool_choice="none"
    )
    client = cast(AsyncOpenAI, object())

    arguments = _InspectableOpenAIProvider(client).request_arguments(request)

    assert arguments["tools"] == []
    assert arguments["tool_choice"] == "none"


def test_provider_adapters_send_required_tool_choice() -> None:
    request = ModelRequest(
        model="test",
        instructions="inspect",
        items=[],
        tools=[
            ToolSpec(
                name="analyze_image",
                description="observe",
                input_schema={"type": "object"},
            )
        ],
        tool_choice="required",
    )
    client = cast(AsyncOpenAI, object())
    anthropic_client = cast(AsyncAnthropic, object())

    responses = _InspectableOpenAIProvider(client).request_arguments(request)
    compatible = _InspectableCompatibleProvider(
        base_url="https://example.test", client=client
    ).request_arguments(request)
    anthropic = _InspectableAnthropicProvider(client=anthropic_client).request_arguments(request)

    assert responses["tool_choice"] == "required"
    assert compatible["tool_choice"] == "required"
    assert anthropic["tool_choice"] == {"type": "any"}
