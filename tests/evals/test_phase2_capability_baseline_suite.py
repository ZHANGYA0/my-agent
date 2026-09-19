from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from my_agent.domain.models import RunStatus
from my_agent.evals.capability_baseline import (
    CapabilityScenario,
    CurrentExpectation,
    build_capability_manifest,
    load_capability_cases,
    summarize_capability_baseline,
)
from my_agent.evals.models import EvalRecord

DATASET = Path(__file__).with_name("phase2_capability_baseline_v1.json")


def _record(task_id: str, *, passed: bool) -> EvalRecord:
    now = datetime.now(UTC)
    return EvalRecord(
        task_id=task_id,
        task_version=1,
        run_id=uuid4(),
        started_at=now,
        ended_at=now,
        duration_ms=1,
        runtime_snapshot={"runtime": "my-agent"},
        final_status=RunStatus.COMPLETED,
        final_output="done",
        trajectory=[],
        grader_passed=passed,
        grader_evidence=["pass:contract" if passed else "fail:contract"],
    )


def test_phase2_baseline_dataset_is_small_frozen_and_covers_four_scenarios() -> None:
    cases = load_capability_cases(DATASET)
    manifest = build_capability_manifest(cases)

    assert len(cases) == 8
    assert {case.scenario for case in cases} == set(CapabilityScenario)
    assert all(
        sum(case.scenario == scenario for case in cases) == 2 for scenario in CapabilityScenario
    )
    assert sum(case.current_expectation == CurrentExpectation.KNOWN_GAP for case in cases) == 3
    assert manifest.dataset_id == "phase2-capability-baseline"
    assert manifest.dataset_version == 1
    assert manifest.frozen
    assert len(manifest.digest) == 64


def test_phase2_baseline_distinguishes_supported_failures_from_known_gaps() -> None:
    cases = load_capability_cases(DATASET)
    manifest = build_capability_manifest(cases)
    records = [
        _record(
            case.task_id,
            passed=case.current_expectation == CurrentExpectation.SUPPORTED,
        )
        for case in cases
    ]

    report = summarize_capability_baseline(cases, records, manifest)

    assert report.contract_passed
    assert report.supported_failures == []
    assert set(report.confirmed_gaps) == {
        case.task_id for case in cases if case.current_expectation == CurrentExpectation.KNOWN_GAP
    }
    assert report.external_comparison_scope == "excluded"
    assert report.external_comparison_status == "not_collected"


def test_phase2_baseline_blocks_missing_or_failed_supported_attempts() -> None:
    cases = load_capability_cases(DATASET)
    manifest = build_capability_manifest(cases)
    supported = next(
        case for case in cases if case.current_expectation == CurrentExpectation.SUPPORTED
    )
    records = [_record(supported.task_id, passed=False)]

    report = summarize_capability_baseline(cases, records, manifest)

    assert not report.contract_passed
    assert report.supported_failures == [supported.task_id]
    assert len(report.missing_attempts) == len(cases) - 1
