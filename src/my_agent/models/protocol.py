"""模型供应商端口, 是核心层与任意 LLM 的唯一边界."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from my_agent.domain.models import (
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelStreamEvent,
)


class ModelProvider(Protocol):
    """所有模型 adapter 都必须返回统一 ModelResponse."""

    @property
    def name(self) -> str: ...

    async def generate(self, request: ModelRequest) -> ModelResponse: ...


@runtime_checkable
class StreamingModelProvider(ModelProvider, Protocol):
    """可逐步交付模型输出的可选端口; 非流式 Provider 仍可使用 generate."""

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]: ...


@runtime_checkable
class CapabilityAwareModelProvider(ModelProvider, Protocol):
    """可显式声明当前 adapter 已实现能力的可选端口。"""

    @property
    def capabilities(self) -> ModelProviderCapabilities: ...
