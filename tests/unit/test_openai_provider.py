from __future__ import annotations

from typing import Any, cast

import pytest
from openai import AsyncOpenAI

from my_agent.composition.settings import Settings
from my_agent.domain.models import ConversationItem, ModelRequest, ToolSpec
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
            items=[ConversationItem.message("user", "echo hello")],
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
    assert client.responses.arguments["parallel_tool_calls"] is False


def test_openai_key_is_loaded_as_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    settings = Settings(provider="openai", model=None)

    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "test-openai-key"
    assert "test-openai-key" not in repr(settings)
