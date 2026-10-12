"""上下文组装和压缩的可替换端口."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, Field

from my_agent.domain.models import ModelInputItem, ModelRequest, RunState, TokenUsage, ToolSpec


class ContextCompactionResult(BaseModel):
    """一次成功压缩的可审计结果."""

    replacement: ModelInputItem
    summary: dict[str, object]
    prompt_version: str
    compactor: str
    model: str | None = None
    usage: TokenUsage | None = None
    validation: dict[str, object] = Field(default_factory=dict)
    trust_level: Literal["structure_validated_untrusted"] = "structure_validated_untrusted"


class ContextBuilder(Protocol):
    """把 RunState 投影成一次模型请求."""

    def build(self, state: RunState, tools: list[ToolSpec]) -> ModelRequest: ...


class ContextCompactor(Protocol):
    """在不改变 AgentLoop 的情况下替换压缩策略."""

    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult: ...


class TokenEstimator(Protocol):
    """估算上下文占用, 不绑定具体 Provider tokenizer."""

    def estimate_items(self, items: list[ModelInputItem], *, include_media: bool = True) -> int: ...

    def estimate_request(self, request: ModelRequest) -> int: ...
