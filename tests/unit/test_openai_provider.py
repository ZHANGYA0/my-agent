from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from openai import AsyncOpenAI
from PIL import Image

from my_agent.composition.settings import Settings
from my_agent.domain.models import (
    INVALID_TOOL_ARGUMENTS_KEY,
    ModelInputItem,
    ModelRequest,
    ToolSpec,
)
from my_agent.models.errors import ModelResponseIncompleteError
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


class FakeMalformedCallResponse(FakeResponse):
    def model_dump(self) -> dict[str, Any]:
        result = super().model_dump()
        result["output"][0]["arguments"] = '{"x":'
        return result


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


class FakeReasoningDelta:
    type = "response.reasoning_text.delta"

    def __init__(self, delta: str) -> None:
        self.delta = delta


class FakeStreamingResponse(FakeResponse):
    output_text = "hello"

    def model_dump(self) -> dict[str, Any]:
        dumped = super().model_dump()
        dumped["output"] = [
            {
                "type": "reasoning",
                "id": "rs_stream",
                "content": [{"type": "reasoning_text", "text": "think"}],
            },
            *dumped["output"],
        ]
        return dumped


class FakeStream:
    async def __aenter__(self) -> FakeStream:
        return self

    async def __aexit__(self, *args: object) -> None:
        del args

    def __aiter__(self) -> FakeStream:
        self._events = iter(
            [FakeReasoningDelta("th"), FakeReasoningDelta("ink"), FakeDelta("hel"), FakeDelta("lo")]
        )
        return self

    async def __anext__(self) -> FakeDelta | FakeReasoningDelta:
        try:
            return next(self._events)
        except StopIteration as error:
            raise StopAsyncIteration from error

    async def get_final_response(self) -> FakeStreamingResponse:
        return FakeStreamingResponse()


class FakeClient:
    def __init__(self) -> None:
        self.responses = FakeResponses()


class FakeIncompleteEvent:
    type = "response.incomplete"

    class Response(FakeResponse):
        status = "incomplete"
        incomplete_details = SimpleNamespace(reason="max_output_tokens")

    response = Response()


class FakeIncompleteStream(FakeStream):
    def __aiter__(self) -> FakeIncompleteStream:
        self._events = iter([FakeReasoningDelta("thinking"), FakeIncompleteEvent()])
        return self


class FakeIncompleteResponses(FakeResponses):
    def stream(self, **kwargs: Any) -> FakeIncompleteStream:
        self.arguments = kwargs
        return FakeIncompleteStream()


class FakeIncompleteClient:
    def __init__(self) -> None:
        self.responses = FakeIncompleteResponses()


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

    assert [(event.type, event.delta) for event in events[:-1]] == [
        ("reasoning_delta", "th"),
        ("reasoning_delta", "ink"),
        ("text_delta", "hel"),
        ("text_delta", "lo"),
    ]
    assert events[-1].response is not None
    assert events[-1].response.final_text == "hello"
    assert events[-1].response.reasoning == "think"
    assert events[-1].response.reasoning_id == "rs_stream"
    assert client.responses.arguments["store"] is False


@pytest.mark.asyncio
async def test_output_limited_stream_retains_partial_response_and_usage() -> None:
    provider = OpenAIResponsesProvider(cast(AsyncOpenAI, cast(object, FakeIncompleteClient())))
    events = [
        event
        async for event in provider.stream(
            ModelRequest(model="test", instructions="safe", items=[]),
        )
    ]
    response = events[-1].response
    assert response is not None
    assert response.stop_reason == "output_limit"
    assert response.reasoning == "thinking"
    assert response.usage.output_tokens == 5
    assert response.tool_calls == []
    assert response.provider_metadata["truncated_tool_calls"] is True


def test_other_incomplete_reasons_still_raise() -> None:
    response = FakeIncompleteEvent.Response()
    response.incomplete_details = SimpleNamespace(reason="content_filter")
    provider = OpenAIResponsesProvider(cast(AsyncOpenAI, object()))
    with pytest.raises(ModelResponseIncompleteError, match="content_filter"):
        provider._normalize(response)


class _ReasoningResponse:
    output_text = "2"

    def model_dump(self) -> dict[str, Any]:
        return {
            "id": "resp-reason",
            "output": [
                {
                    "type": "reasoning",
                    "id": "rs_1",
                    "content": [{"type": "reasoning_text", "text": "add the numbers"}],
                },
                {
                    "type": "function_call",
                    "call_id": "call-1",
                    "name": "echo",
                    "arguments": '{"text":"2"}',
                },
            ],
            "usage": {"input_tokens": 8, "output_tokens": 12, "total_tokens": 20},
        }


class _ReasoningResponses:
    def __init__(self) -> None:
        self.arguments: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> _ReasoningResponse:
        self.arguments = kwargs
        return _ReasoningResponse()


class _ReasoningClient:
    def __init__(self) -> None:
        self.responses = _ReasoningResponses()


@pytest.mark.asyncio
async def test_openai_adapter_extracts_and_passes_back_reasoning() -> None:
    client = _ReasoningClient()
    provider = OpenAIResponsesProvider(cast(AsyncOpenAI, cast(object, client)))
    response = await provider.generate(
        ModelRequest(
            model="test-model",
            instructions="test",
            items=[
                ModelInputItem.message("user", "1+1"),
                ModelInputItem.reasoning("add the numbers", item_id="rs_1"),
            ],
            tools=[],
        )
    )

    assert response.reasoning == "add the numbers"
    assert response.reasoning_id == "rs_1"
    assert client.responses.arguments["input"][1] == {
        "type": "reasoning",
        "id": "rs_1",
        "content": [{"type": "reasoning_text", "text": "add the numbers"}],
        "summary": [],
    }


def test_openai_adapter_materializes_view_image_only_at_request_boundary(tmp_path: Path) -> None:
    target = tmp_path / "sample.png"
    Image.new("RGB", (3, 3), "blue").save(target)
    raw = target.read_bytes()
    result = json.dumps(
        {
            "path": "sample.png",
            "image_input": {
                "source_path": str(target.resolve()),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "media_type": "image/png",
                "total_bytes": len(raw),
                "width": 3,
                "height": 3,
            },
        }
    )
    item = ModelInputItem.tool_result("call-image", "view_image", result)

    mapped = OpenAIResponsesProvider._to_openai_item(item)
    assert mapped["type"] == "function_call_output"
    assert mapped["output"][1]["type"] == "input_image"
    assert mapped["output"][1]["image_url"].startswith("data:image/png;base64,")
    assert "3 x 3 pixels" in mapped["output"][0]["text"]
    assert "base64" not in item.content

    target.write_bytes(b"changed")
    unavailable = OpenAIResponsesProvider._to_openai_item(item)
    assert unavailable["output"] == [
        {"type": "input_text", "text": "Image unavailable or changed; call view_image again."}
    ]


def test_openai_adapter_materializes_bounded_image_region(tmp_path: Path) -> None:
    target = tmp_path / "four.png"
    Image.new("RGB", (8, 6), "red").save(target)
    raw = target.read_bytes()
    result = json.dumps(
        {
            "image_input": {
                "source_path": str(target.resolve()),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "media_type": "image/png",
                "total_bytes": len(raw),
                "width": 8,
                "height": 6,
                "region": {"x": 2, "y": 1, "width": 3, "height": 4},
            }
        }
    )
    item = ModelInputItem.tool_result("crop", "view_image", result)

    mapped = OpenAIResponsesProvider._to_openai_item(item)
    assert "x=2, y=1, width=3, height=4" in mapped["output"][0]["text"]
    encoded = mapped["output"][1]["image_url"].split(",", 1)[1]
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as cropped:
        assert cropped.size == (3, 4)

    invalid = json.loads(result)
    invalid["image_input"]["region"]["width"] = 100
    mapped_invalid = OpenAIResponsesProvider._to_openai_item(
        ModelInputItem.tool_result("crop", "view_image", json.dumps(invalid))
    )
    assert "unavailable" in mapped_invalid["output"][0]["text"]


def test_openai_adapter_preserves_malformed_tool_arguments_as_non_executable() -> None:
    provider = OpenAIResponsesProvider(cast(AsyncOpenAI, object()))
    response = provider._normalize(FakeMalformedCallResponse())

    assert response.tool_calls[0].name == "echo"
    assert response.tool_calls[0].arguments == {
        INVALID_TOOL_ARGUMENTS_KEY: '{"x":',
    }
