"""上下文压缩回归指标."""

from __future__ import annotations

from pydantic import BaseModel, Field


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
