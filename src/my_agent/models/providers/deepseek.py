"""DeepSeek Responses API adapter 和项目默认配置."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

from openai import AsyncOpenAI

from my_agent.domain.models import ModelProviderCapabilities, ModelRequest, ModelStreamEvent
from my_agent.models.providers.openai import OpenAIResponsesProvider

# Endpoint 和模型名不是秘密, 固定在源码中方便复用和审查.
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
# DeepSeek-V4.1-Flash 的官方 API model id 是 ``deepseek-flash``。
DEEPSEEK_DEFAULT_MODEL = "deepseek-flash"
DEEPSEEK_V41_FLASH_ALIAS = "deepseek-v4.1-flash"


@dataclass(frozen=True, slots=True)
class DeepSeekModelProfile:
    context_window_tokens: int
    max_output_tokens: int
    default_output_tokens: int
    default_timeout_seconds: float
    supports_image_input: bool = False

    @property
    def summary_output_tokens(self) -> int:
        """Initial summary cap; output-limit retries may use the full call cap."""

        return max(4_096, self.default_output_tokens // 4)


# The window and maximum are provider-reported. Responses does not publish a
# default output cap; use the provider's 64K thinking-mode Chat default as this
# application's explicit Responses per-call cap.
_V4_PROFILE = DeepSeekModelProfile(
    context_window_tokens=1_048_576,
    max_output_tokens=393_216,
    default_output_tokens=65_536,
    default_timeout_seconds=120.0,
    supports_image_input=True,
)


def deepseek_model_profile(model: str) -> DeepSeekModelProfile | None:
    """Return known model limits; unknown model names retain generic settings."""

    if model in {
        "deepseek-v4-pro",
        "deepseek-flash",
        DEEPSEEK_V41_FLASH_ALIAS,
        "deepseek-v4-flash",
        "deepseek-v4-flash-vision-exp",
    }:
        return _V4_PROFILE
    return None


def normalize_deepseek_model(model: str) -> str:
    """Map the human-facing V4.1 name to DeepSeek's canonical API id."""

    if model == DEEPSEEK_V41_FLASH_ALIAS:
        return "deepseek-flash"
    return model


class DeepSeekResponsesProvider(OpenAIResponsesProvider):
    """基于 OpenAI-compatible Responses API 的 DeepSeek adapter.

    API Key 必须由组合根在运行时传入. 本模块不设置默认密钥, 防止进入源码和 Git 历史.
    """

    def __init__(self, api_key: str, *, client: AsyncOpenAI | None = None) -> None:
        # 只复用官方 OpenAI Python client 的传输和数据模型, 不复用 Agents SDK 循环.
        resolved_client = client or AsyncOpenAI(api_key=api_key, base_url=DEEPSEEK_BASE_URL)
        super().__init__(resolved_client, provider_name="deepseek")

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(
            streaming=True,
            tool_calling=True,
            reasoning_effort=True,
        )

    def _request_arguments(self, request: ModelRequest) -> dict[str, object]:
        arguments = super()._request_arguments(request)
        arguments["model"] = normalize_deepseek_model(request.model)
        return arguments

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        """Delay reasoning-only deltas until a usable response starts.

        If the network drops while only reasoning has arrived, the gateway has
        emitted nothing and can safely retry the whole request. Once visible
        text or a tool-bearing completion begins, normal no-replay rules apply.
        """

        buffered_reasoning: list[ModelStreamEvent] = []
        async for event in super().stream(request):
            if event.type == "reasoning_delta":
                buffered_reasoning.append(event)
                continue
            for pending in buffered_reasoning:
                yield pending
            buffered_reasoning.clear()
            yield event
