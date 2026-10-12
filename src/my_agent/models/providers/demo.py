"""完全离线的确定性 Provider, 用于安装检查和 Runtime 测试."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import uuid4

from my_agent.domain.models import (
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelStreamEvent,
    ToolCall,
)


@dataclass(frozen=True, slots=True)
class DemoModelProfile:
    context_window_tokens: int = 65_536
    max_output_tokens: int = 4_096
    default_output_tokens: int = 2_048
    default_timeout_seconds: float = 30.0
    supports_image_input: bool = False

    @property
    def summary_output_tokens(self) -> int:
        return 4_096


def demo_model_profile(_: str) -> DemoModelProfile:
    """Return the deterministic demo provider's fixed local limits."""

    return DemoModelProfile()


class DemoProvider:
    """不用 LLM 的规则 Provider, 不能用于评价真实 Agent 能力."""

    @property
    def name(self) -> str:
        return "demo"

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(streaming=True, tool_calling=True)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        # 收到 tool_result 说明 Runtime 已完成一次工具回填, 此时结束第二轮.
        if request.items and request.items[-1].kind == "tool_result":
            result = request.items[-1]
            return ModelResponse(final_text=f"工具返回: {result.content}")

        last_user = next(
            (
                item.content
                for item in reversed(request.items)
                if item.kind == "message" and item.role == "user"
            ),
            "",
        )
        # `/echo` 只是为了离线制造一次真实 ToolCall, 验证完整循环.
        if last_user and last_user.startswith("/echo "):
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id=f"demo-{uuid4().hex[:10]}",
                        name="echo",
                        arguments={"text": last_user.removeprefix("/echo ")},
                    )
                ]
            )
        return ModelResponse(final_text=f"演示模式收到: {last_user}")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        response = await self.generate(request)
        if response.final_text:
            yield ModelStreamEvent.text_delta(response.final_text)
        yield ModelStreamEvent.completed(response)
