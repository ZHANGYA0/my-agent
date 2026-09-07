"""Anthropic Messages API adapter."""

from __future__ import annotations

from typing import Any, cast

from anthropic import AsyncAnthropic
from anthropic.types import MessageParam, ToolParam

from my_agent.domain.models import (
    ConversationItem,
    ModelRequest,
    ModelResponse,
    TokenUsage,
    ToolCall,
)

ANTHROPIC_DEFAULT_MODEL = "claude-sonnet-5"


class AnthropicMessagesProvider:
    """在 adapter 内转换 Anthropic content blocks, 不向核心泄漏 SDK 类型."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        client: AsyncAnthropic | None = None,
    ) -> None:
        self._client = client or AsyncAnthropic(api_key=api_key)

    @property
    def name(self) -> str:
        return "anthropic"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        system, messages = self._to_anthropic_messages(request.instructions, request.items)
        tools = cast(
            list[ToolParam],
            [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                }
                for tool in request.tools
            ],
        )
        response = await self._client.messages.create(
            model=request.model,
            max_tokens=request.max_output_tokens or 4_096,
            system=system,
            messages=messages,
            tools=tools,
        )
        raw = response.model_dump()
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in raw.get("content", []):
            if block.get("type") == "text":
                text_parts.append(str(block.get("text", "")))
            elif block.get("type") == "tool_use":
                arguments = block.get("input", {})
                normalized_arguments = (
                    cast(dict[str, Any], arguments) if isinstance(arguments, dict) else {}
                )
                calls.append(
                    ToolCall(
                        call_id=str(block["id"]),
                        name=str(block["name"]),
                        arguments=normalized_arguments,
                    )
                )

        usage = cast(dict[str, int], raw.get("usage") or {})
        input_tokens = usage.get("input_tokens", 0)
        output_tokens = usage.get("output_tokens", 0)
        return ModelResponse(
            response_id=str(raw.get("id", "")) or None,
            final_text="".join(text_parts) or None,
            tool_calls=calls,
            usage=TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=input_tokens + output_tokens,
            ),
            provider_metadata={
                "provider": self.name,
                "stop_reason": raw.get("stop_reason"),
            },
        )

    @staticmethod
    def _to_anthropic_messages(
        instructions: str,
        items: list[ConversationItem],
    ) -> tuple[str, list[MessageParam]]:
        system_parts = [instructions]
        messages: list[MessageParam] = []
        for item in items:
            if item.kind == "message" and item.role == "system":
                if item.content:
                    system_parts.append(item.content)
                continue
            if item.kind == "message":
                role = "assistant" if item.role == "assistant" else "user"
                messages.append(cast(MessageParam, {"role": role, "content": item.content or ""}))
            elif item.kind == "tool_call":
                messages.append(
                    cast(
                        MessageParam,
                        {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": item.call_id or "unknown-call",
                                    "name": item.name or "unknown-tool",
                                    "input": item.arguments or {},
                                }
                            ],
                        },
                    )
                )
            else:
                messages.append(
                    cast(
                        MessageParam,
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": item.call_id or "unknown-call",
                                    "content": item.content or "",
                                    "is_error": item.is_error,
                                }
                            ],
                        },
                    )
                )
        return "\n\n".join(part for part in system_parts if part), messages
