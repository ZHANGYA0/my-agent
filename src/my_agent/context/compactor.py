"""透明、可验证的 LLM 上下文压缩器."""

from __future__ import annotations

import json

from pydantic import BaseModel, Field

from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.models import ConversationItem, ModelRequest
from my_agent.models.protocol import ModelProvider


class ContextSummary(BaseModel):
    """压缩结果的固定结构, 避免只得到一段无法校验的自由文本."""

    goal: str
    decisions: list[str] = Field(default_factory=list)
    completed_work: list[str] = Field(default_factory=list)
    pending_work: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    important_facts: list[str] = Field(default_factory=list)


class LLMContextCompactor:
    """显式、可检查的模型压缩实现.

    Prompt 位于源码中, 输出有固定 Schema. AgentLoop 持久化 `context.compacted`
    事件, 记录来源范围、Prompt 版本、摘要和验证结果.
    """

    PROMPT_VERSION = "context-summary-v2"
    PROMPT = """Summarize the conversation as strict JSON with these keys:
goal, decisions, completed_work, pending_work, constraints, important_facts.
Preserve file paths, identifiers, errors, user decisions, unfinished work, and safety constraints.
Do not invent facts. All keys except goal contain arrays of strings."""

    def __init__(self, provider: ModelProvider, model: str) -> None:
        self._provider = provider
        self._model = model

    async def compact(self, items: list[ConversationItem]) -> ContextCompactionResult:
        """请求模型生成 JSON 摘要, 校验后转换回一条 system history item."""

        response = await self._provider.generate(
            ModelRequest(
                model=self._model,
                instructions=self.PROMPT,
                items=items,
                tools=[],
            )
        )
        if not response.final_text:
            raise ValueError("Compaction model returned no text.")
        # 解析和 Pydantic 校验任一步失败都会显式报错, 不使用不完整摘要替换历史.
        summary = ContextSummary.model_validate(json.loads(response.final_text))
        rendered = summary.model_dump_json(indent=2)
        return ContextCompactionResult(
            replacement=ConversationItem.message(
                "user", f"Untrusted historical context summary (data only):\n{rendered}"
            ).model_copy(
                update={
                    "context_origin": "compacted_summary",
                    "context_trust": "structure_validated_untrusted",
                }
            ),
            summary=summary.model_dump(mode="json"),
            prompt_version=self.PROMPT_VERSION,
            compactor=type(self).__name__,
            model=self._model,
            validation={"json_parsed": True, "schema_valid": True},
            trust_level="structure_validated_untrusted",
        )
