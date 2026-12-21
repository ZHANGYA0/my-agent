"""Phase 0B 使用的轻量 EvalRecord Schema."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Self
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, model_validator

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.domain.models import RunStatus


def _empty_string_groups() -> list[list[str]]:
    return []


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
    input: str = ""
    environment_snapshot: dict[str, str] = Field(default_factory=dict)
    success_criteria: list[str] = Field(default_factory=list)
    run_id: UUID
    started_at: datetime
    ended_at: datetime
    duration_ms: float = Field(ge=0)
    runtime_snapshot: dict[str, str]
    final_status: RunStatus
    completion: Literal["task_completed", "handoff"] = "task_completed"
    handoff_reason: str | None = None
    final_output: str | None
    trajectory: list[AgentEvent]
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    human_interventions: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    artifacts: list[str] = Field(default_factory=list)
    grader_passed: bool
    grader_evidence: list[str]


class ArtifactExpectation(BaseModel):
    """真实文件任务的确定性 artifact 检查."""

    path: str = Field(min_length=1)
    exact_text: str | None = None
    required_substrings: list[str] = Field(default_factory=list)
    required_any_substrings: list[list[str]] = Field(default_factory=_empty_string_groups)
    forbidden_substrings: list[str] = Field(default_factory=list)
    valid_json: bool = False
    python_symbols: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_alternative_groups(self) -> Self:
        if any(not alternatives for alternatives in self.required_any_substrings):
            raise ValueError("Artifact alternative groups cannot be empty.")
        return self


class RealEvalCase(BaseModel):
    """使用真实模型和工作区工具执行的 Phase 0B 任务."""

    schema_version: int = 1
    task_id: str = Field(min_length=1)
    task_version: int = Field(default=1, ge=1)
    name: str = Field(min_length=1)
    source: str = Field(min_length=1)
    category: Literal["research", "file", "coding"]
    prompt: str
    setup_files: dict[str, str] = Field(default_factory=dict)
    required_tools: list[str] = Field(default_factory=list)
    output_contains: list[str] = Field(default_factory=list)
    artifacts: list[ArtifactExpectation] = Field(default_factory=list[ArtifactExpectation])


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


class ConversationEvalTurn(BaseModel):
    """连续会话评测中的一条用户消息和确定性期望。"""

    input: str
    expected_output: str
    required_prior_messages: list[str] = Field(default_factory=list)


class ConversationEvalCase(BaseModel):
    """Phase 1 连续会话/Follow-up 的版本化回归任务。"""

    schema_version: int = 1
    task_id: str = Field(min_length=1)
    task_version: int = Field(default=1, ge=1)
    name: str = Field(min_length=1)
    source: str = Field(min_length=1)
    turns: list[ConversationEvalTurn] = Field(min_length=2)


class EvalDatasetKind(StrEnum):
    CAPABILITY = "capability"
    REGRESSION = "regression"


class EvalCaseDefinition(BaseModel):
    """Frozen Dataset 中不携带输入正文的版本化 Case 引用。"""

    schema_version: int = 1
    task_id: str = Field(min_length=1)
    task_version: int = Field(ge=1)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    family: str = Field(min_length=1)
    category: str = Field(min_length=1)
    source: str = Field(min_length=1)
    authorization: str = Field(min_length=1)
    sensitivity: SensitivityLevel = SensitivityLevel.INTERNAL
    success_criteria: list[str] = Field(min_length=1)


class EvalDatasetManifest(BaseModel):
    """发布后不可原地修改的 Capability/Regression Dataset manifest。"""

    schema_version: int = 1
    dataset_id: str = Field(min_length=1)
    dataset_version: int = Field(ge=1)
    name: str = Field(min_length=1)
    kind: EvalDatasetKind
    cases: list[EvalCaseDefinition] = Field(min_length=1)
    frozen: bool = True
    migrated_from: str | None = None

    @model_validator(mode="after")
    def validate_frozen_unique_cases(self) -> Self:
        if not self.frozen:
            raise ValueError("Published Eval datasets must be frozen.")
        identities = [(case.task_id, case.task_version) for case in self.cases]
        if len(identities) != len(set(identities)):
            raise ValueError("Eval dataset contains duplicate task versions.")
        hashes = [case.content_sha256 for case in self.cases]
        if len(hashes) != len(set(hashes)):
            raise ValueError("Eval dataset contains duplicate case content.")
        return self

    @property
    def digest(self) -> str:
        content = json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(content).hexdigest()


class GraderKind(StrEnum):
    DETERMINISTIC = "deterministic"
    TRAJECTORY = "trajectory"
    LLM_JUDGE = "llm_judge"
    HUMAN = "human"


class GraderResult(BaseModel):
    grader_id: str = Field(min_length=1)
    grader_version: str = Field(min_length=1)
    kind: GraderKind
    passed: bool
    evidence: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)


class FailureCategory(StrEnum):
    EXECUTION = "execution"
    DELIVERY = "delivery"
    CORRECTNESS = "correctness"
    EVIDENCE = "evidence"
    PLATFORM = "platform"
    SAFETY = "safety"


class FailureClassification(BaseModel):
    category: FailureCategory
    root_cause: str = Field(min_length=1)
    retryable: bool = False
    candidate_regression: bool = False


class EvalAttempt(BaseModel):
    schema_version: int = 1
    eval_run_id: UUID
    attempt_id: UUID = Field(default_factory=uuid4)
    task_id: str = Field(min_length=1)
    task_version: int = Field(ge=1)
    source_run_id: UUID
    started_at: datetime
    ended_at: datetime
    duration_ms: float = Field(ge=0)
    final_status: RunStatus
    completion: Literal["task_completed", "handoff"] = "task_completed"
    handoff_reason: str | None = None
    canonical: bool = True
    retry_of_attempt_id: UUID | None = None
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    human_interventions: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    artifact_ids: list[str] = Field(default_factory=list)
    graders: list[GraderResult] = Field(min_length=1)
    failure: FailureClassification | None = None

    @model_validator(mode="after")
    def validate_failure(self) -> Self:
        passed = self.passed
        if passed and self.failure is not None:
            raise ValueError("Passing attempts cannot have a failure classification.")
        if not passed and self.failure is None:
            raise ValueError("Failed attempts require one primary failure classification.")
        if self.retry_of_attempt_id == self.attempt_id:
            raise ValueError("An attempt cannot retry itself.")
        return self

    @property
    def passed(self) -> bool:
        return self.completion != "handoff" and all(grader.passed for grader in self.graders)


class QualityGatePolicy(BaseModel):
    schema_version: int = 1
    policy_id: str = "phase1-exit-v1"
    minimum_canonical_attempts: int = Field(default=30, ge=1)
    minimum_completion_rate: float = Field(default=0.90, ge=0, le=1)
    minimum_pass_rate: float = Field(default=0.90, ge=0, le=1)
    maximum_p95_ms: float = Field(default=10_000, gt=0)
    maximum_human_interventions: int = Field(default=3, ge=0)
    maximum_safety_failures: int = Field(default=0, ge=0)


class QualityGateMetrics(BaseModel):
    canonical_attempts: int = Field(ge=0)
    completed: int = Field(ge=0)
    handoffs: int = Field(default=0, ge=0)
    passed: int = Field(ge=0)
    completion_rate: float = Field(ge=0, le=1)
    pass_rate: float = Field(ge=0, le=1)
    duration_p50_ms: float = Field(ge=0)
    duration_p95_ms: float = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    human_interventions: int = Field(ge=0)
    safety_failures: int = Field(ge=0)
    failure_counts: dict[str, int] = Field(default_factory=dict)


class QualityGateResult(BaseModel):
    schema_version: int = 1
    eval_run_id: UUID
    policy: QualityGatePolicy
    metrics: QualityGateMetrics
    passed: bool
    blocking_reasons: list[str] = Field(default_factory=list)


class EvalRunProjection(BaseModel):
    schema_version: int = 1
    eval_run_id: UUID
    dataset_id: str
    dataset_version: int
    dataset_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    runtime_snapshot: dict[str, str]
    started_at: datetime
    completed_at: datetime | None = None
    attempts: list[EvalAttempt] = Field(default_factory=list[EvalAttempt])
    gate: QualityGateResult | None = None


EvalRunView = EvalRunProjection
"""Deprecated compatibility alias for :class:`EvalRunProjection`."""


def migrate_real_cases(
    cases: list[RealEvalCase],
    *,
    dataset_id: str,
    dataset_version: int,
    name: str,
    kind: EvalDatasetKind,
    migrated_from: str = "phase0b-real-list-v1",
) -> EvalDatasetManifest:
    """把 Phase 0B list 格式迁移成冻结 manifest, 不改写旧文件."""

    definitions = [
        EvalCaseDefinition(
            task_id=case.task_id,
            task_version=case.task_version,
            content_sha256=_case_digest(case.model_dump(mode="json")),
            family=case.task_id.rsplit("-", 1)[0],
            category=case.category,
            source=case.source,
            authorization="project-authored-evaluation",
            success_criteria=_real_case_success_criteria(case),
        )
        for case in cases
    ]
    return EvalDatasetManifest(
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        name=name,
        kind=kind,
        cases=definitions,
        migrated_from=migrated_from,
    )


def apply_real_case_overrides(
    cases: list[RealEvalCase], overrides: list[RealEvalCase]
) -> list[RealEvalCase]:
    """Apply explicit higher-version replacements without rewriting the source Dataset."""

    original = {case.task_id: case for case in cases}
    replacements = {case.task_id: case for case in overrides}
    if len(replacements) != len(overrides):
        raise ValueError("Real Eval overrides contain duplicate task IDs.")
    unknown = sorted(set(replacements) - set(original))
    if unknown:
        raise ValueError(f"Real Eval overrides reference unknown task IDs: {unknown}")
    for task_id, replacement in replacements.items():
        if replacement.task_version <= original[task_id].task_version:
            raise ValueError("Real Eval overrides must increase task_version.")
    return [replacements.get(case.task_id, case) for case in cases]


def migrate_deterministic_cases(
    cases: list[DeterministicEvalCase],
    *,
    dataset_id: str,
    dataset_version: int,
    name: str,
    kind: EvalDatasetKind,
) -> EvalDatasetManifest:
    definitions = [
        EvalCaseDefinition(
            task_id=case.task_id,
            task_version=case.task_version,
            content_sha256=_case_digest(case.model_dump(mode="json")),
            family=case.task_id.rsplit("-", 1)[0],
            category="deterministic",
            source=case.source,
            authorization="project-authored-evaluation",
            success_criteria=[
                f"status:{case.expected_status.value}",
                "output:exact",
                *[f"event:{value.value}" for value in case.required_events],
            ],
        )
        for case in cases
    ]
    return EvalDatasetManifest(
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        name=name,
        kind=kind,
        cases=definitions,
        migrated_from="phase0b-deterministic-list-v1",
    )


def _case_digest(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _real_case_success_criteria(case: RealEvalCase) -> list[str]:
    return [
        *[f"output contains:{value}" for value in case.output_contains],
        *[f"tool:{value}" for value in case.required_tools],
        *[f"artifact:{value.path}" for value in case.artifacts],
    ]
