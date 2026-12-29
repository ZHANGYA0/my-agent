"""上下文压缩回归指标."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import TokenUsage


class CompactionRegressionCase(BaseModel):
    name: str
    compacted_text: str
    required_facts: list[str] = Field(default_factory=list)
    required_instructions: list[str] = Field(default_factory=list)


class CompactionMetrics(BaseModel):
    cases: int
    fact_retention: float
    instruction_retention: float


def measure_compaction(cases: list[CompactionRegressionCase]) -> CompactionMetrics:
    """计算摘要对必须事实和指令的字面保留率."""

    fact_total = sum(len(case.required_facts) for case in cases)
    instruction_total = sum(len(case.required_instructions) for case in cases)
    facts_found = sum(
        fact.casefold() in case.compacted_text.casefold()
        for case in cases
        for fact in case.required_facts
    )
    instructions_found = sum(
        instruction.casefold() in case.compacted_text.casefold()
        for case in cases
        for instruction in case.required_instructions
    )
    return CompactionMetrics(
        cases=len(cases),
        fact_retention=facts_found / fact_total if fact_total else 1.0,
        instruction_retention=(
            instructions_found / instruction_total if instruction_total else 1.0
        ),
    )


class ContextRunMetrics(BaseModel):
    """A replayable task-level measurement; success is supplied by the evaluator."""

    task_succeeded: bool
    model_calls: int
    summary_model_calls: int
    input_tokens: int
    summary_count: int
    tool_result_reads: int
    elapsed_seconds: float


def _summary_attempts(event: AgentEvent) -> int:
    # Older events may omit validation or store null.
    validation: dict[str, Any] = event.payload.get("validation") or {}
    return max(1, len(validation.get("output_cap_attempts") or []))


def measure_context_run(
    events: list[AgentEvent], *, task_succeeded: bool, elapsed_seconds: float
) -> ContextRunMetrics:
    """Collect costs and recovery behavior from durable events, not model claims."""

    input_tokens = sum(
        TokenUsage.model_validate(event.payload.get("usage") or {}).input_tokens
        for event in events
        if event.type
        in {
            EventType.MODEL_COMPLETED,
            EventType.TOOL_RESULT_SUMMARY,
            EventType.CONTEXT_COMPACTED,
            EventType.CONVERSATION_CONTEXT_COMPACTED,
            EventType.CONTEXT_COMPACTION_FAILED,
        }
    )
    summary_model_calls = sum(
        _summary_attempts(event)
        for event in events
        if event.type
        in {
            EventType.TOOL_RESULT_SUMMARY,
            EventType.CONTEXT_COMPACTED,
            EventType.CONVERSATION_CONTEXT_COMPACTED,
            EventType.CONTEXT_COMPACTION_FAILED,
        }
        and event.payload.get("usage") is not None
    )
    result_reads = sum(
        event.payload.get("call", {}).get("name") in {"tool_result_read", "tool_result_search"}
        for event in events
        if event.type == EventType.TOOL_COMPLETED
    )
    return ContextRunMetrics(
        task_succeeded=task_succeeded,
        model_calls=sum(event.type == EventType.MODEL_STARTED for event in events)
        + summary_model_calls,
        summary_model_calls=summary_model_calls,
        input_tokens=input_tokens,
        summary_count=sum(
            event.type in {EventType.CONTEXT_COMPACTED, EventType.CONVERSATION_CONTEXT_COMPACTED}
            for event in events
        ),
        tool_result_reads=result_reads,
        elapsed_seconds=max(0.0, elapsed_seconds),
    )
