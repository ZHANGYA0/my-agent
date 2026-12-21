"""DeepSeek Responses API adapter 和项目默认配置."""

from __future__ import annotations

import hashlib
import time
from typing import TYPE_CHECKING, Any

from my_agent.domain.models import ModelProviderCapabilities, ModelRequest

# Endpoint 和模型名不是秘密, 固定在源码中方便复用和审查.
from my_agent.models.defaults import DEEPSEEK_BASE_URL as DEEPSEEK_BASE_URL

# DeepSeek-V4.1-Flash 的官方 API model id 是 ``deepseek-flash``。
from my_agent.models.defaults import DEEPSEEK_DEFAULT_MODEL as DEEPSEEK_DEFAULT_MODEL
from my_agent.models.defaults import DEEPSEEK_V41_FLASH_ALIAS as DEEPSEEK_V41_FLASH_ALIAS
from my_agent.models.image_files import ImageFileCache, UploadedImage
from my_agent.models.image_preparation import DEFAULT_IMAGE_MAX_DIMENSION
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
        model_aliases: dict[str, str] | None = None,
        image_max_dimension: int = DEFAULT_IMAGE_MAX_DIMENSION,
        image_file_reuse: bool = True,
    ) -> None:
        # 只复用官方 OpenAI Python client 的传输和数据模型, 不复用 Agents SDK 循环.
        super().__init__(
            client,
            provider_name="deepseek",
            api_key=api_key,
            base_url=DEEPSEEK_BASE_URL,
            api_capture=api_capture,
            max_retries=max_retries,
            image_max_dimension=image_max_dimension,
            model_aliases=model_aliases,
        )
        self._image_files = ImageFileCache() if image_file_reuse else None

    async def _prepare_request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        arguments = await super()._prepare_request_arguments(request)
        # The documented image/file contract is for Flash. Other models stay unchanged.
        if self._image_files is not None and arguments["model"] == "deepseek-flash":
            await self._image_files.replace_inline_images(arguments, self._upload_image)
        return arguments

    async def _upload_image(self, data: bytes, media_type: str) -> UploadedImage:
        suffix = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[media_type]
        name = f"image-{hashlib.sha256(data).hexdigest()}.{suffix}"
        # Explicit expiry prevents accumulating permanent server-side images.
        started = time.time()
        result = await self._client.files.create(
            file=(name, data, media_type),
            purpose="user_data",
            expires_after={"anchor": "created_at", "seconds": 3600},
        )
        if result.bytes != len(data):
            raise ValueError("Uploaded image size does not match prepared bytes.")
        return UploadedImage(
            result.id, min(float(result.expires_at or started + 3600), started + 3600)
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
        arguments["model"] = normalize_deepseek_model(str(arguments["model"]))
        return arguments
