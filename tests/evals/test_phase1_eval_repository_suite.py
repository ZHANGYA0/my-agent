from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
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
        dataset_id="phase1-eval-contract",
        dataset_version=1,
        name="Phase 1 Eval contract",
        kind=EvalDatasetKind.CAPABILITY,
        cases=[
            EvalCaseDefinition(
                task_id="eval-contract-1",
                task_version=1,
                content_sha256=content_hash,
                family="eval-contract",
                category="governance",
                source="project-authored",
                authorization="project-authored-evaluation",
                success_criteria=["event replay succeeds"],
            )
        ],
    )


def _attempt(
    eval_run_id: UUID,
    *,
    passed: bool,
    canonical: bool = True,
    retry_of_attempt_id: UUID | None = None,
) -> EvalAttempt:
    now = datetime.now(UTC)
    return EvalAttempt(
        eval_run_id=eval_run_id,
        task_id="eval-contract-1",
        task_version=1,
        source_run_id=uuid4(),
        started_at=now,
        ended_at=now,
        duration_ms=25,
        final_status=RunStatus.COMPLETED,
        canonical=canonical,
        retry_of_attempt_id=retry_of_attempt_id,
        graders=[
            GraderResult(
                grader_id="event-contract",
                grader_version="1",
                kind=GraderKind.DETERMINISTIC,
                passed=passed,
                evidence=["replayed" if passed else "required output missing"],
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


async def test_versioned_phase1_eval_repository_cases_execute_their_contracts() -> None:
    raw_cases: list[dict[str, str]] = json.loads(
        Path(__file__).with_name("phase1_eval_repository_cases.json").read_text(encoding="utf-8")
    )
    expected_case_ids = {case["case_id"] for case in raw_cases}
    store = InMemoryEventStore()
    repository = EventBackedEvalRepository(store)
    manifest = _manifest()
    started = await repository.start_run(
        manifest,
        runtime_snapshot={"runtime": "my-agent", "api_key": "must-not-persist"},
    )

    with pytest.raises(ValueError, match="cannot be changed"):
        await repository.start_run(
            _manifest("b" * 64),
            runtime_snapshot={"runtime": "my-agent"},
        )
    freeze_passed = manifest.digest == _manifest().digest

    failed = _attempt(started.eval_run_id, passed=False)
    await repository.record_attempt(failed)
    retry = _attempt(
        started.eval_run_id,
        passed=True,
        canonical=False,
        retry_of_attempt_id=failed.attempt_id,
    )
    await repository.record_attempt(retry)
    attempt_identity_passed = retry.retry_of_attempt_id == failed.attempt_id and not retry.canonical
    grader_failure_passed = (
        failed.graders[0].grader_version == "1"
        and failed.failure is not None
        and failed.failure.category == FailureCategory.DELIVERY
    )

    completed = await repository.complete_run(
        started.eval_run_id,
        QualityGatePolicy(
            minimum_canonical_attempts=1,
            minimum_completion_rate=1,
            minimum_pass_rate=1,
            maximum_p95_ms=100,
        ),
    )
    assert completed.gate is not None
    gate_passed = (
        not completed.gate.passed
        and completed.gate.metrics.canonical_attempts == 1
        and completed.gate.metrics.passed == 0
        and completed.gate.blocking_reasons == ["pass_rate_below_threshold"]
    )

    replayed = await EventBackedEvalRepository(store).get_run(started.eval_run_id)
    replay_passed = (
        replayed == completed
        and [event.type for event in await store.load(started.eval_run_id)]
        == [
            EventType.RUN_STARTED,
            EventType.EVAL_DATASET_FROZEN,
            EventType.EVAL_RUN_STARTED,
            EventType.EVAL_ATTEMPT_RECORDED,
            EventType.EVAL_ATTEMPT_RECORDED,
            EventType.EVAL_GATE_EVALUATED,
            EventType.EVAL_RUN_COMPLETED,
            EventType.RUN_COMPLETED,
        ]
        and "must-not-persist" not in repr(await store.load_all())
    )
    outcomes = {
        "phase1-eval-dataset-freeze": freeze_passed,
        "phase1-eval-attempt-identity": attempt_identity_passed,
        "phase1-eval-grader-failure": grader_failure_passed,
        "phase1-eval-quality-gate": gate_passed,
        "phase1-eval-event-replay": replay_passed,
    }
    assert expected_case_ids == set(outcomes)
    assert all(outcomes.values())
