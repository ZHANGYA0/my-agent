"""OpenAI Responses API 格式转换 adapter.

该文件是允许依赖 OpenAI SDK 的基础设施边界. AgentLoop 只接触 ModelRequest 和
ModelResponse, 因此更换 Provider 不会改变核心状态机.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, cast

from openai import AsyncOpenAI
from openai.types.responses import ResponseInputParam

from my_agent.domain.models import (
    ModelInputItem,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelStreamEvent,
    TokenUsage,
    ToolCall,
)


class OpenAIResponsesProvider:
    """把统一领域对象转换成 OpenAI Responses API 请求和响应.

    adapter 刻意使用 `store=False`. 本地事件保持唯一事实源, OpenAI 类型不离开本模块.
    `provider_name` 允许 DeepSeek 等兼容服务复用格式转换, 同时保留正确的事件标识.
    """

    def __init__(
        self,
        client: AsyncOpenAI | None = None,
        *,
        provider_name: str = "openai",
        api_key: str | None = None,
    ) -> None:
        self._client = client or AsyncOpenAI(api_key=api_key)
        self._provider_name = provider_name

    @property
    def name(self) -> str:
        return self._provider_name

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(streaming=True, tool_calling=True, reasoning_effort=True)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """发起一次模型调用, 将输出归一化为文本、ToolCall 和 TokenUsage."""

        response = cast(
            Any, await self._client.responses.create(**self._request_arguments(request))
        )
        return self._normalize(response)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        """把 SDK 推理/文本 delta 和最终 Response 转成稳定领域事件."""

        async with self._client.responses.stream(**self._request_arguments(request)) as stream:
            async for event in stream:
                event_type = getattr(event, "type", None)
                delta = getattr(event, "delta", "")
                if not delta:
                    continue
                if event_type in {
                    "response.reasoning_text.delta",
                    "response.reasoning_summary_text.delta",
                }:
                    yield ModelStreamEvent.reasoning_delta(str(delta))
                elif event_type == "response.output_text.delta":
                    yield ModelStreamEvent.text_delta(str(delta))
            response = cast(Any, await stream.get_final_response())
        yield ModelStreamEvent.completed(self._normalize(response))

    def _request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        """构造 Responses API 参数, 流式和非流式路径保持完全一致."""

        # Responses API 接受 message、function_call 和 function_call_output 的混合输入.
        arguments: dict[str, Any] = {
            "model": request.model,
            "instructions": request.instructions,
            "input": cast(
                ResponseInputParam,
                [self._to_openai_item(item) for item in request.items],
            ),
            "tools": [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                    "strict": False,
                }
                for tool in request.tools
            ],
            # Runtime 会逐个完成参数/Policy 检查; 只并行执行 R0 无副作用调用。
            "parallel_tool_calls": True,
            "max_output_tokens": request.max_output_tokens,
            "store": False,
        }
        if request.reasoning_effort is not None:
            arguments["reasoning"] = {"effort": request.reasoning_effort}
        if request.output_format == "json_object":
            # Responses API 通过 text.format 启用 JSON mode; 核心请求不暴露 SDK 类型。
            arguments["text"] = {"format": {"type": "json_object"}}
        return arguments

    def _normalize(self, response: Any) -> ModelResponse:
        """从最终 SDK Response 提取领域结果."""

        # model_dump 只在 adapter 内使用. 下面提取完字段后不再向外传播厂商对象.
        raw = cast(dict[str, Any], response.model_dump())
        calls: list[ToolCall] = []
        reasoning_parts: list[str] = []
        reasoning_id: str | None = None
        for item in raw.get("output", []):
            item_type = item.get("type")
            if item_type == "reasoning":
                if reasoning_id is None:
                    raw_id = item.get("id")
                    if isinstance(raw_id, str) and raw_id:
                        reasoning_id = raw_id
                reasoning_parts.extend(_reasoning_texts(item))
                continue
            if item_type != "function_call":
                continue
            arguments = item.get("arguments", "{}")
            calls.append(
                ToolCall(
                    call_id=item.get("call_id") or item.get("id") or "unknown-call",
                    name=item["name"],
                    arguments=json.loads(arguments) if isinstance(arguments, str) else arguments,
                )
            )

        usage = cast(dict[str, int], raw.get("usage") or {})
        return ModelResponse(
            response_id=raw.get("id"),
            final_text=response.output_text or None,
            reasoning="".join(reasoning_parts) or None,
            reasoning_id=reasoning_id,
            tool_calls=calls,
            usage=TokenUsage(
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
            ),
            provider_metadata={"provider": self.name},
        )

    @staticmethod
    def _to_openai_item(item: ModelInputItem) -> dict[str, Any]:
        """把领域历史项转换为 Responses API input item."""

        if item.kind == "message":
            return {"role": item.role, "content": item.content or ""}
        if item.kind == "reasoning":
            payload: dict[str, Any] = {
                "type": "reasoning",
                "content": [{"type": "reasoning_text", "text": item.content or ""}],
                # OpenAI 的 reasoning input item 要求 summary 字段; DeepSeek 的无状态
                # Responses API 接受同一兼容形状, 并使用 content 续接思考过程。
                "summary": [],
            }
            if item.item_id:
                payload["id"] = item.item_id
            return payload
        if item.kind == "tool_call":
            # 重新发送 tool_call 语义, 使恢复后的 run 不依赖 previous_response_id.
            return {
                "type": "function_call",
                "call_id": item.call_id,
                "name": item.name,
                "arguments": json.dumps(item.arguments or {}, ensure_ascii=False),
            }
        # tool_result 必须携带同一个 call_id, 模型才能关联原始调用.
        return {
            "type": "function_call_output",
            "call_id": item.call_id,
            "output": item.content or "",
        }


def _reasoning_texts(item: dict[str, Any]) -> list[str]:
    parts: list[str] = []
    raw_content: object = item.get("content")
    content = cast(list[object], raw_content) if isinstance(raw_content, list) else []
    for raw_part in content:
        if not isinstance(raw_part, dict):
            continue
        part = cast(dict[str, Any], raw_part)
        if part.get("type") in {"reasoning_text", "summary_text"} and part.get("text"):
            parts.append(str(part["text"]))
    return parts
