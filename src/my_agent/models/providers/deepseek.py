"""DeepSeek Responses API adapter 和项目默认配置."""

from __future__ import annotations

from openai import AsyncOpenAI

from my_agent.domain.models import ModelProviderCapabilities
from my_agent.models.providers.openai import OpenAIResponsesProvider

# Endpoint 和模型名不是秘密, 固定在源码中方便复用和审查.
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_DEFAULT_MODEL = "deepseek-v4-pro"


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
