from __future__ import annotations

import json
from pathlib import Path

from scripts.report_terminal_bench import collect_run, inspect_trial, safe_excerpt, write_report


def test_empty_preparation_failure_is_not_called_a_solver_failure(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps(
            {
                "status": "finished",
                "pending_tasks": [],
                "task_results": [
                    {
                        "task": "synthetic",
                        "status": "preparation_error",
                        "reward": None,
                        "error": "download unavailable",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    rows = collect_run(run)
    assert rows[0]["reward"] is None and rows[0]["trials"] == []
    output = tmp_path / "report"
    write_report([run], output, {})
    assert "待核验" in (output / "README.md").read_text(encoding="utf-8")


def test_partial_event_line_is_not_declared_complete(tmp_path: Path) -> None:
    native = tmp_path / "agent/native"
    native.mkdir(parents=True)
    (native / "events.jsonl").write_text(
        '{"sequence":1,"type":"model.started"}\n{', encoding="utf-8"
    )
    trial = inspect_trial(tmp_path)
    assert trial["event_counts"] == {"model.started": 1}
    assert trial["warnings"]
    assert trial["native_status"] is None


def test_review_is_scoped_to_exact_attempt_batch(tmp_path: Path) -> None:
    run = tmp_path / "new-attempt"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps(
            {
                "status": "finished",
                "pending_tasks": [],
                "task_results": [{"task": "synthetic", "status": "scored", "reward": 0}],
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "report"
    write_report([run], output, {"old-attempt/synthetic": {"category": "old diagnosis"}})
    assert "old diagnosis" not in (output / "case-001.md").read_text(encoding="utf-8")


def test_report_excerpt_redacts_common_credentials() -> None:
    synthetic_key = "sk-" + "1234567890abcdef12345678"
    assert "sk-" not in safe_excerpt("key " + synthetic_key)
    assert "private-value" not in safe_excerpt("Authorization: Bearer private-value")


def test_completed_attempt_timing_is_preserved_without_model_text(tmp_path: Path) -> None:
    native = tmp_path / "agent/native"
    native.mkdir(parents=True)
    (native / "events.jsonl").write_text(
        json.dumps(
            {
                "sequence": 1,
                "type": "model.completed",
                "payload": {
                    "provider_metadata": {
                        "gateway_attempts": [
                            {
                                "elapsed_seconds": 150,
                                "timeout_seconds": 120,
                                "timeout_mode": "stream_idle",
                            }
                        ]
                    },
                    "reasoning": "must not be copied into the report",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    trial = inspect_trial(tmp_path)
    assert trial["completed_model_attempts"][0]["elapsed_seconds"] == 150
    assert "must not be copied" not in json.dumps(trial)
    assert trial["completed_events_without_usage"] == 1


def test_usage_is_recoverable_even_when_native_final_is_absent(tmp_path: Path) -> None:
    native = tmp_path / "agent/native"
    native.mkdir(parents=True)
    event = {
        "sequence": 1,
        "type": "model.completed",
        "payload": {"usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}},
    }
    (native / "events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    trial = inspect_trial(tmp_path)
    assert trial["native_status"] is None and trial["usage"] is None
    assert trial["usage_from_completed_model_events"]["total_tokens"] == 12
    assert trial["completed_events_without_usage"] == 0


def test_official_success_and_runtime_exception_are_both_counted(tmp_path: Path) -> None:
    run = tmp_path / "cohort"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps(
            {
                "status": "finished",
                "pending_tasks": [],
                "task_results": [
                    {"task": "synthetic", "status": "trial_error", "reward": 1, "n_errors": 1}
                ],
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "report"
    write_report([run], output, {})
    report = (output / "README.md").read_text(encoding="utf-8")
    assert "| cohort | 1 | 1 | 0 | 1 | 0 | 0 |" in report


def test_recovered_reward_provenance_is_not_a_fabricated_harbor_result(tmp_path: Path) -> None:
    run = tmp_path / "recovered"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps(
            {
                "status": "interrupted_driver_lost_observed",
                "pending_tasks": [],
                "task_results": [
                    {
                        "task": "synthetic",
                        "status": "trial_error",
                        "reward": 1,
                        "n_errors": 1,
                        "reward_source": "original_official_verifier_artifact_recovered",
                        "observer_error_type": "DriverProcessLostObserved",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "report"
    write_report([run], output, {})
    details = (output / "case-001.md").read_text(encoding="utf-8")
    assert "original_official_verifier_artifact_recovered" in details
    assert "DriverProcessLostObserved" in details
    assert "不代表已补写" in details
    assert not (run / "tasks/synthetic/jobs/trial/result.json").exists()
