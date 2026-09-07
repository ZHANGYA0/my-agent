"""Phase 0B 使用的轻量 EvalRecord Schema."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import RunStatus


class DeterministicEvalCase(BaseModel):
    """一个可用确定性结果检查裁决的版本化任务."""

    schema_version: int = 1
    task_id: str = Field(min_length=1)
    task_version: int = Field(default=1, ge=1)
    name: str = Field(min_length=1)
    source: str = Field(min_length=1)
    input: str
    expected_status: RunStatus
    expected_output: str
    required_events: list[EventType] = Field(default_factory=lambda: list[EventType]())
    allowed_side_effects: list[str] = Field(default_factory=list)


class EvalRecord(BaseModel):
    """一次任务尝试的自包含记录; Phase 1 再按查询需求拆分领域对象."""

    schema_version: int = 1
    record_id: UUID = Field(default_factory=uuid4)
    attempt_id: UUID = Field(default_factory=uuid4)
    task_id: str
    task_version: int
    run_id: UUID
    started_at: datetime
    ended_at: datetime
    duration_ms: float = Field(ge=0)
    runtime_snapshot: dict[str, str]
    final_status: RunStatus
    final_output: str | None
    trajectory: list[AgentEvent]
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    human_interventions: int = Field(default=0, ge=0)
    grader_passed: bool
    grader_evidence: list[str]


class EvalSummary(BaseModel):
    """Phase 0B 报告使用的最小聚合指标."""

    attempts: int = Field(ge=0)
    passed: int = Field(ge=0)
    pass_rate: float = Field(ge=0, le=1)
    duration_p50_ms: float = Field(ge=0)
    duration_p95_ms: float = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    human_interventions: int = Field(ge=0)
    status_counts: dict[str, int]
