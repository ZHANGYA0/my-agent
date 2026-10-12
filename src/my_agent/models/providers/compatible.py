"""Generic local OpenAI-compatible Chat Completions adapter."""

from __future__ import annotations

import json
from typing import Any, cast

from openai import AsyncOpenAI

from my_agent.domain.models import (
    ModelInputItem,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    TokenUsage,
    ToolCall,
)
from my_agent.models.tool_arguments import decode_tool_arguments


class OpenAICompatibleChatProvider:
    """Normalize a user-configured Chat Completions endpoint at the adapter boundary."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self._client = client or AsyncOpenAI(
            base_url=base_url,
            api_key=api_key or "local-compatible",
        )

    @property
    def name(self) -> str:
        return "compatible"

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        # Only capabilities covered by the generic Chat Completions contract are declared.
        return ModelProviderCapabilities(tool_calling=True)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        response = cast(
            Any,
            await self._client.chat.completions.create(**self._request_arguments(request)),
        )
        raw = cast(dict[str, Any], response.model_dump())
        choices = cast(list[dict[str, Any]], raw.get("choices") or [])
        if not choices:
            raise ValueError("Compatible endpoint returned no choices.")
        message = cast(dict[str, Any], choices[0].get("message") or {})
        calls: list[ToolCall] = []
        for raw_call in cast(list[dict[str, Any]], message.get("tool_calls") or []):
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
            final_text=_text_content(message.get("content")),
            tool_calls=calls,
            usage=TokenUsage(
                input_tokens=usage.get("prompt_tokens", 0),
                output_tokens=usage.get("completion_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
            ),
            provider_metadata={"provider": self.name},
        )

    def _request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        messages = [
            *(
                [{"role": "system", "content": request.instructions}]
                if request.instructions
                else []
            ),
            *[self._message(item) for item in request.items if item.kind != "reasoning"],
        ]
        arguments: dict[str, Any] = {
            "model": request.model,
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
