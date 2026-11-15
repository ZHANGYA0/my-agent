# Adapter contract tests intentionally inspect private wire-conversion helpers.
# pyright: reportPrivateUsage=false

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.domain.models import ModelInputItem, ModelRequest, ToolSpec
from my_agent.models.errors import ModelResponseIncompleteError
from my_agent.models.providers.volcengine import (
    VOLCENGINE_AGENT_PLAN_BASE_URL,
    VOLCENGINE_DEFAULT_MODEL,
    VolcengineResponsesProvider,
    volcengine_model_profile,
)


class _Response:
    output_text = "done"

    def model_dump(self) -> dict[str, Any]:
        return {
            "id": "volcengine-test",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call-1",
                    "name": "echo",
                    "arguments": '{"text":"hello"}',
                }
            ],
            "usage": {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14},
        }


class _ArkResponse:
    """The official Ark response has model_dump but no output_text property."""

    status = "completed"

    def model_dump(self) -> dict[str, Any]:
        return {
            "id": "ark-test",
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "OK"}],
                }
            ],
            "usage": {"input_tokens": 4, "output_tokens": 1, "total_tokens": 5},
        }


class _Responses:
    def __init__(self, events: list[Any] | None = None) -> None:
        self.arguments: dict[str, Any] = {}
        self.events = events

    async def create(self, **kwargs: Any) -> Any:
        self.arguments = kwargs
        if kwargs.get("stream"):
            return _Stream(self.events or [])
        return _Response()


class _Stream:
    def __init__(self, events: list[Any]) -> None:
        self.events = events
        self.closed = False

    async def __aenter__(self) -> _Stream:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None

    def __aiter__(self) -> Any:
        async def iterate() -> Any:
            for event in self.events:
                yield event

        return iterate()

    async def close(self) -> None:
        self.closed = True


class _StalledCloseStream(_Stream):
    def __aiter__(self) -> Any:
        async def iterate() -> Any:
            yield SimpleNamespace(type="response.output_text.delta", delta="partial")
            await asyncio.Event().wait()

        return iterate()

    async def close(self) -> None:
        await asyncio.Event().wait()


class _Client:
    def __init__(self, events: list[Any] | None = None) -> None:
        self.responses = _Responses(events)


class _StalledResponses(_Responses):
    async def create(self, **kwargs: Any) -> Any:
        self.arguments = kwargs
        return _StalledCloseStream([])


class _StalledClient:
    def __init__(self) -> None:
        self.responses = _StalledResponses()


def test_agent_plan_secret_default_model_and_endpoint_are_separate() -> None:
    marker = "VOLCENGINE-TEST-SECRET"
    settings = Settings(provider="volcengine", volcengine_api_key=SecretStr(marker))
    provider = build_provider(settings)

    assert settings.resolved_model == VOLCENGINE_DEFAULT_MODEL
    assert marker not in repr(settings)
    assert isinstance(provider, VolcengineResponsesProvider)
    assert provider.name == "volcengine"
    assert str(provider._client._base_url) == VOLCENGINE_AGENT_PLAN_BASE_URL + "/"
    assert provider.capabilities.streaming
    assert provider.capabilities.tool_calling
    assert provider.capabilities.reasoning_effort


def test_agent_plan_model_switch_uses_its_own_profile() -> None:
    settings = Settings(provider="volcengine", model="ark-code-latest")
    profile = volcengine_model_profile(settings.resolved_model)

    assert profile is not None
    assert profile.context_window_tokens == 256_000
    assert profile.max_output_tokens == 32_000
    assert volcengine_model_profile("deepseek-v4.1-flash") is not None
    doubao_profile = volcengine_model_profile("doubao-seed-2.1-lite")
    assert doubao_profile is not None
    assert doubao_profile.supports_image_input
    assert doubao_profile.context_window_tokens == 1_024_000
    doubao_pro_profile = volcengine_model_profile("doubao-seed-2.1-pro")
    assert doubao_pro_profile is not None
    assert doubao_pro_profile.supports_image_input
    assert volcengine_model_profile("unverified-model") is None


def test_agent_plan_requires_subscription_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MY_AGENT_VOLCENGINE_API_KEY", raising=False)
    with pytest.raises(ValueError, match="MY_AGENT_VOLCENGINE_API_KEY"):
        build_provider(Settings(provider="volcengine"))


def test_kimi_profile_is_explicit_without_changing_default_model() -> None:
    profile = volcengine_model_profile("kimi-k3")
    assert profile is not None
    assert profile.context_window_tokens == 1_024_000
    assert profile.max_output_tokens == 131_072
    assert profile.default_output_tokens == 131_072
    assert profile.summary_output_tokens == 32_768
    assert profile.supports_image_input
    assert not profile.terminal_json_output
    assert Settings(provider="volcengine").resolved_model == "deepseek-v4.1-flash"


@pytest.mark.asyncio
async def test_agent_plan_responses_adapter_preserves_tool_contract() -> None:
    client = _Client()
    provider = VolcengineResponsesProvider("unused", client=cast(AsyncOpenAI, cast(object, client)))
    response = await provider.generate(
        ModelRequest(
            model="deepseek-v4.1-flash",
            instructions="Use echo.",
            items=[ModelInputItem.message("user", "hello")],
            tools=[ToolSpec(name="echo", description="echo", input_schema={"type": "object"})],
            max_output_tokens=2_048,
        )
    )

    assert response.tool_calls[0].name == "echo"
    assert response.tool_calls[0].arguments == {"text": "hello"}
    assert response.usage.total_tokens == 14
    assert response.provider_metadata == {"provider": "volcengine"}
    assert client.responses.arguments["model"] == "deepseek-v4.1-flash"
    assert client.responses.arguments["store"] is False
    assert client.responses.arguments["max_output_tokens"] == 2_048


@pytest.mark.asyncio
async def test_agent_plan_stream_emits_deltas_and_final_tool_response() -> None:
    client = _Client(
        [
            SimpleNamespace(type="response.output_text.delta", delta="done"),
            SimpleNamespace(type="response.reasoning_summary_text.delta", delta="thinking"),
            SimpleNamespace(
                type="response.output_item.added",
                item=SimpleNamespace(type="function_call", arguments=None),
            ),
            SimpleNamespace(type="response.function_call_arguments.delta", delta='{"text":'),
            SimpleNamespace(type="response.completed", response=_Response()),
        ]
    )
    provider = VolcengineResponsesProvider("unused", client=cast(AsyncOpenAI, cast(object, client)))
    events = [
        event
        async for event in provider.stream(
            ModelRequest(model="deepseek-v4.1-flash", instructions="test", items=[])
        )
    ]

    assert [event.type for event in events] == ["text_delta", "reasoning_delta", "completed"]
    assert client.responses.arguments["stream"] is True
    assert events[-1].response is not None
    assert events[-1].response.tool_calls[0].name == "echo"
    assert events[-1].response.reasoning == "thinking"


def test_agent_plan_normalizes_official_sdk_message_text() -> None:
    provider = VolcengineResponsesProvider("unused")

    response = provider._normalize(_ArkResponse())

    assert response.final_text == "OK"
    assert response.usage.total_tokens == 5


class _ArkSummaryReasoningResponse(_ArkResponse):
    def __init__(self, *, with_content: bool = False) -> None:
        self.with_content = with_content

    def model_dump(self) -> dict[str, Any]:
        raw = super().model_dump()
        item: dict[str, Any] = {
            "type": "reasoning",
            "id": "rs_ark",
            "summary": [
                {"type": "summary_text", "text": "provider "},
                {"type": "summary_text", "text": "reported reasoning"},
            ],
        }
        if self.with_content:
            item["content"] = [{"type": "reasoning_text", "text": "primary content"}]
        raw["output"].insert(0, item)
        return raw


def test_agent_plan_preserves_summary_field_reasoning_for_replay() -> None:
    provider = VolcengineResponsesProvider("unused")
    response = provider._normalize(_ArkSummaryReasoningResponse())

    assert response.reasoning == "provider reported reasoning"
    assert response.reasoning_id == "rs_ark"
    request = ModelRequest(
        model="deepseek-v4.1-flash",
        instructions="test",
        items=[ModelInputItem.reasoning(response.reasoning, item_id=response.reasoning_id)],
    )
    wire = provider._request_arguments(request)["input"]
    assert wire == [
        {
            "type": "reasoning",
            "id": "rs_ark",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": "provider reported reasoning"}],
        }
    ]


def test_agent_plan_does_not_duplicate_content_and_summary_reasoning() -> None:
    provider = VolcengineResponsesProvider("unused")
    response = provider._normalize(_ArkSummaryReasoningResponse(with_content=True))

    assert response.reasoning == "primary content"
    assert response.reasoning_id == "rs_ark"


@pytest.mark.asyncio
@pytest.mark.parametrize("with_final_reasoning", [False, True])
async def test_agent_plan_stream_reasoning_fallback_does_not_duplicate_or_replace_final(
    with_final_reasoning: bool,
) -> None:
    final = _ArkSummaryReasoningResponse() if with_final_reasoning else _Response()
    client = _Client(
        [
            SimpleNamespace(type="response.reasoning_summary_text.delta", delta="stream summary"),
            SimpleNamespace(type="response.reasoning_text.delta", delta="stream full text"),
            SimpleNamespace(type="response.completed", response=final),
        ]
    )
    provider = VolcengineResponsesProvider("unused", client=cast(AsyncOpenAI, cast(object, client)))
    events = [
        event
        async for event in provider.stream(
            ModelRequest(model="deepseek-v4.1-flash", instructions="test", items=[])
        )
    ]
    assert events[-1].response is not None
    assert events[-1].response.reasoning == (
        "provider reported reasoning" if with_final_reasoning else "stream full text"
    )


@pytest.mark.asyncio
async def test_agent_plan_stream_requires_completed_event() -> None:
    client = _Client([SimpleNamespace(type="response.output_text.delta", delta="partial")])
    provider = VolcengineResponsesProvider("unused", client=cast(AsyncOpenAI, cast(object, client)))

    with pytest.raises(RuntimeError, match=r"without response\.completed"):
        _ = [
            event
            async for event in provider.stream(
                ModelRequest(model="deepseek-v4.1-flash", instructions="test", items=[])
            )
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["max_output_tokens", "content_filter"])
async def test_agent_plan_stream_recovers_only_output_limit(reason: str) -> None:
    class IncompleteResponse(_Response):
        status = "incomplete"
        incomplete_details = SimpleNamespace(reason=reason)

    client = _Client(
        [
            SimpleNamespace(
                type="response.incomplete",
                response=IncompleteResponse(),
            )
        ]
    )
    provider = VolcengineResponsesProvider("unused", client=cast(AsyncOpenAI, cast(object, client)))

    request = ModelRequest(model="deepseek-v4.1-flash", instructions="test", items=[])
    if reason == "max_output_tokens":
        events = [event async for event in provider.stream(request)]
        response = events[-1].response
        assert response is not None and response.stop_reason == "output_limit"
        assert response.tool_calls == []
        assert response.usage.output_tokens == 4
    else:
        with pytest.raises(ModelResponseIncompleteError, match=reason):
            _ = [event async for event in provider.stream(request)]


@pytest.mark.asyncio
async def test_agent_plan_stream_rejects_failed_response() -> None:
    client = _Client(
        [
            SimpleNamespace(
                type="response.failed",
                response=SimpleNamespace(error=SimpleNamespace(message="provider failed")),
            )
        ]
    )
    provider = VolcengineResponsesProvider("unused", client=cast(AsyncOpenAI, cast(object, client)))

    with pytest.raises(RuntimeError, match="provider failed"):
        _ = [
            event
            async for event in provider.stream(
                ModelRequest(model="deepseek-v4.1-flash", instructions="test", items=[])
            )
        ]


@pytest.mark.asyncio
async def test_agent_plan_stream_cancellation_does_not_wait_for_stalled_close() -> None:
    client = _StalledClient()
    provider = VolcengineResponsesProvider("unused", client=cast(AsyncOpenAI, cast(object, client)))

    async def consume() -> None:
        async for _ in provider.stream(
            ModelRequest(model="deepseek-v4.1-flash", instructions="test", items=[])
        ):
            pass

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.02):
            await consume()
