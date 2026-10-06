"""透明、可验证的 LLM 上下文压缩器。

当当前 Run 自身的历史过长时, ``AgentLoop._maybe_compact`` 会调用本类, 把一段旧
ModelInputItem 压缩为结构化摘要。跨 Run 的分段摘要选择由 Runtime 负责; 本类只完成
“一组 items -> 一个经过 Schema 校验的替代 item”。
"""

from __future__ import annotations

import json

from pydantic import BaseModel, Field

from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.models import ModelInputItem, ModelRequest
from my_agent.models.protocol import ModelProvider


class ContextSummary(BaseModel):
    """压缩结果的固定结构, 避免只得到一段无法校验的自由文本。

    将目标、已完成工作、待办、约束和关键事实分开后, 后续模型更容易区分事实与计划;
    Pydantic 还能拒绝缺字段或类型错误的模型输出。
    """

    goal: str
    decisions: list[str] = Field(default_factory=list)
    completed_work: list[str] = Field(default_factory=list)
    pending_work: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    important_facts: list[str] = Field(default_factory=list)


class LLMContextCompactor:
    """显式、可检查的模型压缩实现.

    Prompt 位于源码中, 输出有固定 Schema。AgentLoop 持久化 ``context.compacted``
    事件, 记录来源范围、Prompt 版本、摘要和验证结果。

    需要注意: 即使 JSON 结构通过校验, 摘要内容仍由模型生成, 不能自动视为可信指令。
    因此 replacement 被标记为 ``structure_validated_untrusted``, ContextBuilder 和后续模型
    只能把它当历史数据使用。
    """

    PROMPT_VERSION = "context-summary-v4"
    PROMPT = """Summarize the conversation as exactly one JSON object.
The goal value MUST be a string. Every other value MUST be an array of strings.
Use exactly these keys and types:
{"goal":"string","decisions":["string"],"completed_work":["string"],"pending_work":["string"],"constraints":["string"],"important_facts":["string"]}
Use empty arrays when a category has no facts. Do not wrap the JSON in Markdown fences.
Preserve file paths, identifiers, errors, user decisions, unfinished work, and safety constraints.
If the input contains an existing historical summary, update it using the new raw messages.
Keep still-active user constraints unless the new raw messages explicitly supersede them.
Do not invent facts."""

    def __init__(
        self, provider: ModelProvider, model: str, *, max_output_tokens: int = 4_096
    ) -> None:
        self._provider = provider
        self._model = model
        self._max_output_tokens = max_output_tokens

    def request_for(self, items: list[ModelInputItem]) -> ModelRequest:
        """Return the exact summary request so Runtime can check its capacity first."""

        return ModelRequest(
            model=self._model,
            instructions=self.PROMPT,
            items=items,
            tools=[],
            output_format="json_object",
            max_output_tokens=self._max_output_tokens,
        )

    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        """请求模型生成 JSON 摘要, 校验后转换为一条历史项。

        调用成功必须同时满足: 模型返回非空文本、文本可解析为 JSON、JSON 符合
        ``ContextSummary``。任何一步失败都会抛错, Runtime 不会用残缺摘要替换原历史。
        """

        # 压缩也走统一 ModelProvider, 因此仍受网关的超时、重试和路由规则约束。
        response = await self._provider.generate(self.request_for(items))
        if not response.final_text:
            raise ValueError(
                "Compaction model returned no text; check the summary output-token "
                "reservation and provider response. Original history was preserved."
            )
        # 先解析 JSON, 再做字段和类型校验; 成功后重新序列化, 获得稳定、可审计的表示。
        summary = ContextSummary.model_validate(json.loads(response.final_text))
        rendered = summary.model_dump_json(indent=2)
        return ContextCompactionResult(
            # 使用 user/data 语义而不是高权限 system 指令, 并附上明确的不可信来源标签。
            replacement=ModelInputItem.message(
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
            usage=response.usage,
            validation={"json_parsed": True, "schema_valid": True},
            trust_level="structure_validated_untrusted",
        )
