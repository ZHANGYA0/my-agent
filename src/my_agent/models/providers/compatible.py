"""Generic local OpenAI-compatible Chat Completions adapter."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any, cast

from my_agent.domain.models import (
    ModelInputItem,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    TokenUsage,
    ToolCall,
)
from my_agent.models.image_preparation import DEFAULT_IMAGE_MAX_DIMENSION
from my_agent.models.lazy_client import LazyClient
from my_agent.models.providers.openai import tool_result_image_parts
from my_agent.models.tool_arguments import decode_tool_arguments
from my_agent.observability.api_capture import ApiCaptureStore
from my_agent.observability.http_capture import capture_async_client

if TYPE_CHECKING:
    from openai import AsyncOpenAI


class OpenAICompatibleChatProvider:
    """Normalize a user-configured Chat Completions endpoint at the adapter boundary."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        client: AsyncOpenAI | None = None,
        api_capture: ApiCaptureStore | None = None,
        provider_name: str = "compatible",
        supports_image_input: bool = False,
        model_aliases: dict[str, str] | None = None,
        image_max_dimension: int = DEFAULT_IMAGE_MAX_DIMENSION,
    ) -> None:
        def create_client() -> AsyncOpenAI:
            from openai import AsyncOpenAI

            return AsyncOpenAI(
                base_url=base_url,
                api_key=api_key or "local-compatible",
                http_client=(
                    capture_async_client(
                        api_capture, provider=provider_name, timeout=600, follow_redirects=True
                    )
                    if api_capture is not None
                    else None
                ),
            )

        self._client = (
            client if client is not None else cast("AsyncOpenAI", LazyClient(create_client))
        )
        self._provider_name = provider_name
        self._supports_image_input = supports_image_input
        self._model_aliases = dict(model_aliases or {})
        if image_max_dimension < 1:
            raise ValueError("Image max dimension must be positive.")
        self._image_max_dimension = image_max_dimension

    @property
    def name(self) -> str:
        return self._provider_name

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        # Only capabilities covered by the generic Chat Completions contract are declared.
        return ModelProviderCapabilities(tool_calling=True)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        response = cast(
            Any,
            await self._client.chat.completions.create(
                **await asyncio.to_thread(self._request_arguments, request)
            ),
        )
        raw = cast(dict[str, Any], response.model_dump())
        choices = cast(list[dict[str, Any]], raw.get("choices") or [])
        if not choices:
            raise ValueError("Compatible endpoint returned no choices.")
        message = cast(dict[str, Any], choices[0].get("message") or {})
        output_limit = choices[0].get("finish_reason") == "length"
        calls: list[ToolCall] = []
        for raw_call in cast(list[dict[str, Any]], message.get("tool_calls") or []):
            if output_limit:
                continue
            function = cast(dict[str, Any], raw_call.get("function") or {})
            arguments = function.get("arguments") or "{}"
            calls.append(
                ToolCall(
                    call_id=str(raw_call.get("id") or "unknown-call"),
                    name=str(function["name"]),
                    arguments=decode_tool_arguments(arguments),
                )
            )
        usage = cast(dict[str, int], raw.get("usage") or {})
        return ModelResponse(
            response_id=str(raw.get("id")) if raw.get("id") is not None else None,
            stop_reason="output_limit" if output_limit else "stop",
            final_text=_text_content(message.get("content")),
            tool_calls=calls,
            usage=TokenUsage(
                input_tokens=usage.get("prompt_tokens", 0),
                output_tokens=usage.get("completion_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
            ),
            provider_metadata={
                "provider": self.name,
                **(
                    {"truncated_tool_calls": True}
                    if output_limit and message.get("tool_calls")
                    else {}
                ),
            },
        )

    def _request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        messages = [
            *(
                [{"role": "system", "content": request.instructions}]
                if request.instructions
                else []
            ),
            *[
                message
                for item in request.items
                if item.kind != "reasoning"
                for message in self._messages(item)
            ],
        ]
        arguments: dict[str, Any] = {
            "model": self._model_aliases.get(request.model, request.model),
            "messages": cast(Any, messages),
        }
        if request.tools:
            arguments["tools"] = cast(
                Any,
                [
                    {
                        "type": "function",
                        "function": {
                            "name": tool.name,
                            "description": tool.description,
                            "parameters": tool.input_schema,
                        },
                    }
                    for tool in request.tools
                ],
            )
            if request.tool_choice == "none":
                arguments["tool_choice"] = "none"
            elif request.tool_choice == "required":
                arguments["tool_choice"] = "required"
        if request.max_output_tokens is not None:
            arguments["max_tokens"] = request.max_output_tokens
        if request.output_format == "json_object":
            # Chat Completions 与 Responses API 使用不同参数名, 在 adapter 边界完成转换。
            arguments["response_format"] = {"type": "json_object"}
        return arguments

    def _messages(self, item: ModelInputItem) -> list[dict[str, Any]]:
        message = self._message(item)
        if not self._supports_image_input or item.kind != "tool_result" or item.is_error:
            return [message]
        parts = tool_result_image_parts(item, max_dimension=self._image_max_dimension) or []
        images = [
            {"type": "image_url", "image_url": {"url": part["image_url"]}}
            for part in parts
            if part.get("type") == "input_image"
        ]
        texts = [str(part["text"]) for part in parts if part.get("type") == "input_text"]
        if texts:
            message["content"] = "\n".join(texts)
        # Chat Completions accepts image parts on user messages, not tool messages.
        if images:
            return [
                message,
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Images from tool result {item.call_id}."},
                        *images,
                    ],
                },
            ]
        return [message]

    @staticmethod
    def _message(item: ModelInputItem) -> dict[str, Any]:
        if item.kind == "message":
            return {"role": item.role, "content": item.content or ""}
        if item.kind == "tool_call":
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": item.call_id,
                        "type": "function",
                        "function": {
                            "name": item.name,
                            "arguments": json.dumps(item.arguments or {}, ensure_ascii=False),
                        },
                    }
                ],
            }
        return {
            "role": "tool",
            "tool_call_id": item.call_id,
            "content": item.content or "",
        }


def _text_content(value: object) -> str | None:
    if isinstance(value, str):
        return value or None
    if isinstance(value, list):
        parts: list[str] = []
        for raw_part in cast(list[object], value):
            if not isinstance(raw_part, dict):
                continue
            part = cast(dict[str, Any], raw_part)
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
        return "".join(parts) or None
    return None
