"""Anthropic Messages API adapter."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, cast

from my_agent.domain.models import (
    ModelInputItem,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelStreamEvent,
    TokenUsage,
    ToolCall,
)
from my_agent.models.defaults import ANTHROPIC_DEFAULT_MODEL as ANTHROPIC_DEFAULT_MODEL
from my_agent.models.lazy_client import LazyClient
from my_agent.models.stream_activity import FrameKind, record_adapter_frame
from my_agent.observability.api_capture import ApiCaptureStore
from my_agent.observability.http_capture import capture_async_client

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from anthropic.types import MessageParam, ToolParam


class AnthropicMessagesProvider:
    """在 adapter 内转换 Anthropic content blocks, 不向核心泄漏 SDK 类型."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        client: AsyncAnthropic | None = None,
        api_capture: ApiCaptureStore | None = None,
    ) -> None:
        def create_client() -> AsyncAnthropic:
            from anthropic import AsyncAnthropic

            return AsyncAnthropic(
                api_key=api_key,
                http_client=(
                    capture_async_client(
                        api_capture, provider="anthropic", timeout=600, follow_redirects=True
                    )
                    if api_capture is not None
                    else None
                ),
            )

        self._client = (
            client if client is not None else cast("AsyncAnthropic", LazyClient(create_client))
        )

    @property
    def name(self) -> str:
        return "anthropic"

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(streaming=True, tool_calling=True)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        response = cast(Any, await self._client.messages.create(**self._request_arguments(request)))
        return self._normalize(response)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        async with self._client.messages.stream(**self._request_arguments(request)) as stream:
            async for event in stream:
                # text_stream hides active tool-argument deltas. Observe the raw
                # public event iterator without changing requests or final output.
                kind: FrameKind = "other"
                text: str | None = None
                if event.type == "content_block_delta":
                    delta = event.delta
                    if delta.type == "text_delta" and delta.text:
                        kind, text = "text", delta.text
                    elif delta.type == "input_json_delta" and delta.partial_json:
                        kind = "tool"
                    elif delta.type == "thinking_delta" and delta.thinking:
                        kind = "reasoning"
                record_adapter_frame(kind)
                if text:
                    yield ModelStreamEvent.text_delta(text)
            response = cast(Any, await stream.get_final_message())
        yield ModelStreamEvent.completed(self._normalize(response))

    def _request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        system, messages = self._to_anthropic_messages(request.instructions, request.items)
        tools = cast(
            "list[ToolParam]",
            [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                }
                for tool in request.tools
            ],
        )
        arguments: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_output_tokens or 4_096,
            "system": system,
            "messages": messages,
            "tools": tools,
        }
        if request.tool_choice == "none" and tools:
            arguments["tool_choice"] = {"type": "none"}
        elif request.tool_choice == "required" and tools:
            arguments["tool_choice"] = {"type": "any"}
        return arguments

    def _normalize(self, response: Any) -> ModelResponse:
        raw = cast(dict[str, Any], response.model_dump())
        output_limit = raw.get("stop_reason") == "max_tokens"
        truncated_calls = False
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in raw.get("content", []):
            if block.get("type") == "text":
                text_parts.append(str(block.get("text", "")))
            elif block.get("type") == "tool_use":
                if output_limit:
                    truncated_calls = True
                    continue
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
            stop_reason="output_limit" if output_limit else "stop",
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
                **({"truncated_tool_calls": True} if truncated_calls else {}),
            },
        )

    @staticmethod
    def _to_anthropic_messages(
        instructions: str,
        items: list[ModelInputItem],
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
                messages.append(cast("MessageParam", {"role": role, "content": item.content or ""}))
            elif item.kind == "tool_call":
                messages.append(
                    cast(
                        "MessageParam",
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
            elif item.kind == "tool_result":
                messages.append(
                    cast(
                        "MessageParam",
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
