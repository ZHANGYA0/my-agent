from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from my_agent.domain.events import EventType
from my_agent.domain.models import RunStatus
from my_agent.evals.models import (
    EvalAttempt,
    EvalCaseDefinition,
    EvalDatasetKind,
    EvalDatasetManifest,
    FailureCategory,
    FailureClassification,
    GraderKind,
    GraderResult,
    QualityGatePolicy,
)
from my_agent.evals.repository import EventBackedEvalRepository
from my_agent.storage.in_memory_event_store import InMemoryEventStore


def _manifest(content_hash: str = "a" * 64) -> EvalDatasetManifest:
    return EvalDatasetManifest(
        dataset_id="phase1-regression",
        dataset_version=1,
        name="Phase 1 regression",
        kind=EvalDatasetKind.REGRESSION,
        cases=[
            EvalCaseDefinition(
                task_id="case-1",
                task_version=1,
                content_sha256=content_hash,
                family="case",
                category="coding",
                source="project-authored",
                authorization="project-authored-evaluation",
                success_criteria=["status=completed"],
            )
        ],
    )


def _attempt(eval_run_id: UUID, *, passed: bool = True) -> EvalAttempt:
    now = datetime.now(UTC)
    return EvalAttempt(
        eval_run_id=eval_run_id,
        task_id="case-1",
        task_version=1,
        source_run_id=uuid4(),
        started_at=now,
        ended_at=now,
        duration_ms=20,
        final_status=RunStatus.COMPLETED,
        graders=[
            GraderResult(
                grader_id="contract",
                grader_version="1",
                kind=GraderKind.DETERMINISTIC,
                passed=passed,
                evidence=["pass:status" if passed else "fail:output_missing=value"],
            )
        ],
        failure=(
            None
            if passed
            else FailureClassification(
                category=FailureCategory.DELIVERY,
                root_cause="required_output_missing",
                candidate_regression=True,
            )
        ),
    )


async def test_event_backed_repository_freezes_records_replays_and_gates() -> None:
    store = InMemoryEventStore()
    repository = EventBackedEvalRepository(store)
    started = await repository.start_run(
        _manifest(),
        runtime_snapshot={
            "runtime": "my-agent",
            "provider": "demo",
            "secret": "must-be-dropped",
        },
    )
    await repository.record_attempt(_attempt(started.eval_run_id))

    completed = await repository.complete_run(
        started.eval_run_id,
        QualityGatePolicy(minimum_canonical_attempts=1, maximum_p95_ms=100),
    )
    replayed = await repository.get_run(started.eval_run_id)

    assert completed == replayed
    assert completed.gate is not None and completed.gate.passed
    assert completed.runtime_snapshot == {"runtime": "my-agent", "provider": "demo"}
    event_types = [event.type for event in await store.load(started.eval_run_id)]
    assert event_types == [
        EventType.RUN_STARTED,
        EventType.EVAL_DATASET_FROZEN,
        EventType.EVAL_RUN_STARTED,
        EventType.EVAL_ATTEMPT_RECORDED,
        EventType.EVAL_GATE_EVALUATED,
        EventType.EVAL_RUN_COMPLETED,
        EventType.RUN_COMPLETED,
    ]
    assert "must-be-dropped" not in repr(await store.load_all())


async def test_frozen_dataset_version_rejects_changed_content() -> None:
    store = InMemoryEventStore()
    repository = EventBackedEvalRepository(store)
    await repository.start_run(_manifest(), runtime_snapshot={"runtime": "my-agent"})

    with pytest.raises(ValueError, match="cannot be changed"):
        await repository.start_run(_manifest("b" * 64), runtime_snapshot={"runtime": "my-agent"})


async def test_attempt_identity_retry_and_completion_are_immutable() -> None:
    store = InMemoryEventStore()
    repository = EventBackedEvalRepository(store)
    run = await repository.start_run(_manifest(), runtime_snapshot={"runtime": "my-agent"})
    first = _attempt(run.eval_run_id, passed=False)
    await repository.record_attempt(first)
    retry = _attempt(run.eval_run_id)
    retry = retry.model_copy(update={"canonical": False, "retry_of_attempt_id": first.attempt_id})
    await repository.record_attempt(retry)
    completed = await repository.complete_run(
        run.eval_run_id,
        QualityGatePolicy(
            minimum_canonical_attempts=1,
            minimum_completion_rate=1,
            minimum_pass_rate=1,
        ),
    )

    assert completed.gate is not None
    assert completed.gate.passed is False
    assert completed.gate.blocking_reasons == ["pass_rate_below_threshold"]
    assert completed.gate.metrics.failure_counts == {"delivery": 1}
    with pytest.raises(ValueError, match="immutable"):
        await repository.record_attempt(_attempt(run.eval_run_id))


def test_dataset_rejects_duplicate_content_even_under_different_ids() -> None:
    case = _manifest().cases[0]
    duplicate = case.model_copy(update={"task_id": "case-2"})

    with pytest.raises(ValueError, match="duplicate case content"):
        EvalDatasetManifest(
            dataset_id="bad",
            dataset_version=1,
            name="bad",
            kind=EvalDatasetKind.CAPABILITY,
            cases=[case, duplicate],
        )
