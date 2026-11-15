"""DeepSeek Responses API adapter 和项目默认配置."""

from __future__ import annotations

from typing import TYPE_CHECKING

from my_agent.domain.models import ModelProviderCapabilities, ModelRequest

# Endpoint 和模型名不是秘密, 固定在源码中方便复用和审查.
from my_agent.models.defaults import DEEPSEEK_BASE_URL as DEEPSEEK_BASE_URL

# DeepSeek-V4.1-Flash 的官方 API model id 是 ``deepseek-flash``。
from my_agent.models.defaults import DEEPSEEK_DEFAULT_MODEL as DEEPSEEK_DEFAULT_MODEL
from my_agent.models.defaults import DEEPSEEK_V41_FLASH_ALIAS as DEEPSEEK_V41_FLASH_ALIAS
from my_agent.models.profiles import (
    DeepSeekModelProfile as DeepSeekModelProfile,
)
from my_agent.models.profiles import (
    deepseek_model_profile as deepseek_model_profile,
)
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.observability.api_capture import ApiCaptureStore

if TYPE_CHECKING:
    from openai import AsyncOpenAI


def normalize_deepseek_model(model: str) -> str:
    """Map the human-facing V4.1 name to DeepSeek's canonical API id."""

    if model == DEEPSEEK_V41_FLASH_ALIAS:
        return "deepseek-flash"
    return model


class DeepSeekResponsesProvider(OpenAIResponsesProvider):
    """基于 OpenAI-compatible Responses API 的 DeepSeek adapter.

    API Key 必须由组合根在运行时传入. 本模块不设置默认密钥, 防止进入源码和 Git 历史.
    推理和正文直接复用父类的流式交付; 推理阶段断线由 Runtime 的有界重试处理.
    """

    def __init__(
        self,
        api_key: str,
        *,
        client: AsyncOpenAI | None = None,
        api_capture: ApiCaptureStore | None = None,
        max_retries: int | None = None,
    ) -> None:
        # 只复用官方 OpenAI Python client 的传输和数据模型, 不复用 Agents SDK 循环.
        super().__init__(
            client,
            provider_name="deepseek",
            api_key=api_key,
            base_url=DEEPSEEK_BASE_URL,
            api_capture=api_capture,
            max_retries=max_retries,
        )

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
