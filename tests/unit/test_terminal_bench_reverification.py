import json

import pytest

from scripts import reverify_terminal_bench as replay
from scripts.reverify_terminal_bench import pytest_evidence, validate_artifacts


def test_raw_zero_with_no_test_execution_is_not_model_failure():
    evidence = pytest_evidence("uvx: command not found", "0\n")
    assert evidence["original_script_reward"] == 0
    assert evidence["correctness_tests_started"] is False


def test_collection_failure_never_counts_as_answer_verification():
    assert not pytest_evidence(
        "collected 0 items / 1 error\nERROR collecting test_outputs.py", "0"
    )["correctness_tests_started"]


def test_real_pass_and_correctness_start_are_independent_fields():
    result = pytest_evidence("collected 6 items\n6 passed", "1")
    assert result["original_script_reward"] == 1
    assert result["correctness_tests_started"]


def test_missing_reward_remains_unknown():
    assert pytest_evidence("collected 2 items", None)["original_script_reward"] is None


def test_missing_artifact_blocks_replay():
    with pytest.raises(ValueError):
        validate_artifacts([])


def test_never_restore_into_official_tests():
    with pytest.raises(ValueError):
        validate_artifacts([{"target": "/tests/test_outputs.py"}])


def test_original_running_cohort_defers_without_any_process(tmp_path, monkeypatch, capsys):
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"status": "running"}))
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"wait_for_baseline_manifest": str(baseline)}))
    output = tmp_path / "must-not-start"
    monkeypatch.setattr("sys.argv", ["reverify", "--plan", str(plan), "--output", str(output)])
    monkeypatch.setattr(
        replay, "CommandJournal", lambda *a, **k: pytest.fail("Process journal started")
    )
    replay.main()
    assert "deferred_original_baseline_running" in capsys.readouterr().out
    assert not output.exists()


def test_changed_answer_bytes_are_rejected_before_proof(tmp_path, monkeypatch):
    monkeypatch.setattr(replay, "BASE", tmp_path)
    source = tmp_path / "answer"
    source.write_text("changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        validate_artifacts([{"target": "/app/answer", "source": str(source), "sha256": "0" * 64}])


def test_report_separates_old_timeout_and_new_correctness():
    report = replay.report_text(
        {
            "status": "finished",
            "results": [
                {
                    "task": "synthetic",
                    "original_reward": {"reward": 0},
                    "original_exception": "AgentTimeoutError",
                    "original_script_reward": 1,
                    "correctness_tests_started": True,
                    "status": "verified",
                }
            ],
        }
    )
    assert "AgentTimeoutError" in report and "| 0 |" in report and "| 1 | True |" in report
    assert "不是新的 Agent 准确率" in report
