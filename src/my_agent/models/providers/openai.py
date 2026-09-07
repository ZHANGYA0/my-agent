"""OpenAI Responses API 格式转换 adapter.

该文件是允许依赖 OpenAI SDK 的基础设施边界. AgentLoop 只接触 ModelRequest 和
ModelResponse, 因此更换 Provider 不会改变核心状态机.
"""

from __future__ import annotations

import json
from typing import Any, cast

from openai import AsyncOpenAI
from openai.types.responses import ResponseInputParam

from my_agent.domain.models import (
    ConversationItem,
    ModelRequest,
    ModelResponse,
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

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """发起一次模型调用, 将输出归一化为文本、ToolCall 和 TokenUsage."""

        # Responses API 接受 message、function_call 和 function_call_output 的混合输入.
        response = await self._client.responses.create(
            model=request.model,
            instructions=request.instructions,
            input=cast(
                ResponseInputParam,
                [self._to_openai_item(item) for item in request.items],
            ),
            tools=[
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                    "strict": False,
                }
                for tool in request.tools
            ],
            parallel_tool_calls=False,
            max_output_tokens=request.max_output_tokens,
            store=False,
        )
        # model_dump 只在 adapter 内使用. 下面提取完字段后不再向外传播厂商对象.
        raw = response.model_dump()
        calls: list[ToolCall] = []
        for item in raw.get("output", []):
            if item.get("type") != "function_call":
                continue
            arguments = item.get("arguments", "{}")
            # 厂商返回的 arguments 通常是 JSON 字符串, 领域层统一保存 dict.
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
            tool_calls=calls,
            usage=TokenUsage(
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
            ),
            provider_metadata={"provider": self.name},
        )

    @staticmethod
    def _to_openai_item(item: ConversationItem) -> dict[str, Any]:
        """把三种领域历史项转换为 Responses API input item."""

        if item.kind == "message":
            return {"role": item.role, "content": item.content or ""}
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
