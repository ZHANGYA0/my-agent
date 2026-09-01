"""模型供应商端口, 是核心层与任意 LLM 的唯一边界."""

from __future__ import annotations

from typing import Protocol

from my_agent.domain.models import ModelRequest, ModelResponse


class ModelProvider(Protocol):
    """所有模型 adapter 都必须返回统一 ModelResponse."""

    @property
    def name(self) -> str: ...

    async def generate(self, request: ModelRequest) -> ModelResponse: ...
