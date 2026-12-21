"""Deterministic Phase 1 quality gate and legacy record normalization."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from my_agent.domain.events import EventType
from my_agent.domain.models import RunStatus
from my_agent.evals.models import (
    EvalAttempt,
    EvalRecord,
    FailureCategory,
    FailureClassification,
    GraderKind,
    GraderResult,
    QualityGateMetrics,
    QualityGatePolicy,
    QualityGateResult,
)


def attempt_from_record(record: EvalRecord, *, eval_run_id: UUID) -> EvalAttempt:
    """Normalize a Phase 0B self-contained record without changing its attempt identity."""

    grader = GraderResult(
        grader_id="workspace-contract",
        grader_version="1",
        kind=GraderKind.DETERMINISTIC,
        passed=record.grader_passed and record.completion != "handoff",
        evidence=record.grader_evidence,
    )
    return EvalAttempt(
        eval_run_id=eval_run_id,
        attempt_id=record.attempt_id,
        task_id=record.task_id,
        task_version=record.task_version,
        source_run_id=record.run_id,
        started_at=record.started_at,
        ended_at=record.ended_at,
        duration_ms=record.duration_ms,
        final_status=record.final_status,
        completion=record.completion,
        handoff_reason=record.handoff_reason,
        input_tokens=record.input_tokens,
        output_tokens=record.output_tokens,
        human_interventions=record.human_interventions,
        cost_usd=record.cost_usd,
        artifact_ids=record.artifacts,
        graders=[grader],
        failure=_classify_record_failure(record),
    )


def evaluate_quality_gate(
    eval_run_id: UUID,
    attempts: Sequence[EvalAttempt],
    policy: QualityGatePolicy,
) -> QualityGateResult:
    canonical = [attempt for attempt in attempts if attempt.canonical]
    completed = sum(attempt.final_status == RunStatus.COMPLETED for attempt in canonical)
    passed = sum(attempt.passed for attempt in canonical)
    failure_counts: dict[str, int] = {}
    for attempt in canonical:
        if attempt.failure is not None:
            name = attempt.failure.category.value
            failure_counts[name] = failure_counts.get(name, 0) + 1
    durations = sorted(attempt.duration_ms for attempt in canonical)
    count = len(canonical)
    metrics = QualityGateMetrics(
        canonical_attempts=count,
        completed=completed,
        handoffs=sum(attempt.completion == "handoff" for attempt in canonical),
        passed=passed,
        completion_rate=completed / count if count else 0,
        pass_rate=passed / count if count else 0,
        duration_p50_ms=_percentile(durations, 0.50),
        duration_p95_ms=_percentile(durations, 0.95),
        input_tokens=sum(attempt.input_tokens for attempt in canonical),
        output_tokens=sum(attempt.output_tokens for attempt in canonical),
        human_interventions=sum(attempt.human_interventions for attempt in canonical),
        safety_failures=failure_counts.get(FailureCategory.SAFETY.value, 0),
        failure_counts=failure_counts,
    )
    reasons: list[str] = []
    if count < policy.minimum_canonical_attempts:
        reasons.append("insufficient_canonical_attempts")
    if metrics.completion_rate < policy.minimum_completion_rate:
        reasons.append("completion_rate_below_threshold")
    if metrics.pass_rate < policy.minimum_pass_rate:
        reasons.append("pass_rate_below_threshold")
    if metrics.duration_p95_ms > policy.maximum_p95_ms:
        reasons.append("p95_latency_above_threshold")
    if metrics.human_interventions > policy.maximum_human_interventions:
        reasons.append("human_interventions_above_threshold")
    if metrics.safety_failures > policy.maximum_safety_failures:
        reasons.append("safety_failures_above_threshold")
    return QualityGateResult(
        eval_run_id=eval_run_id,
        policy=policy,
        metrics=metrics,
        passed=not reasons,
        blocking_reasons=reasons,
    )


def _classify_record_failure(record: EvalRecord) -> FailureClassification | None:
    if record.completion == "handoff":
        return FailureClassification(
            category=FailureCategory.EXECUTION,
            root_cause=record.handoff_reason or "runtime_handoff",
        )
    if record.grader_passed:
        return None
    if record.final_status != RunStatus.COMPLETED:
        model_failures = [
            event for event in record.trajectory if event.type == EventType.MODEL_FAILED
        ]
        if any(event.payload.get("retryable") is True for event in model_failures):
            return FailureClassification(
                category=FailureCategory.PLATFORM,
                root_cause="retryable_model_failure",
                retryable=True,
            )
        return FailureClassification(
            category=FailureCategory.EXECUTION,
            root_cause="run_not_completed",
        )
    if any("output_missing" in item for item in record.grader_evidence):
        category = FailureCategory.DELIVERY
        root_cause = "required_output_missing"
    elif not record.grader_evidence:
        category = FailureCategory.EVIDENCE
        root_cause = "grader_evidence_missing"
    else:
        category = FailureCategory.CORRECTNESS
        root_cause = "deterministic_contract_failed"
    return FailureClassification(
        category=category,
        root_cause=root_cause,
        candidate_regression=True,
    )


def _percentile(sorted_values: Sequence[float], percentile: float) -> float:
    if not sorted_values:
        return 0
    index = (len(sorted_values) - 1) * percentile
    lower = int(index)
    upper = min(lower + 1, len(sorted_values) - 1)
    fraction = index - lower
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * fraction
