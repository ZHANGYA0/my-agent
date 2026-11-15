from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.cache_terminal_bench_image import hub_reference
from scripts.replay_terminal_bench import replay
from scripts.run_terminal_bench import summarize_job


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("example/team:20260101", ("example/team", "20260101")),
        ("docker.io/library/python:3.13", ("library/python", "3.13")),
        ("busybox:1.37", ("library/busybox", "1.37")),
    ],
)
def test_hub_image_references(value: str, expected: tuple[str, str]) -> None:
    assert hub_reference(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "ghcr.io/example/team:v1",
        "example/team",
        "example/team@sha256:abc",
    ],
)
def test_unknown_origins_and_unpinned_tasks_are_not_silently_rewritten(value: str) -> None:
    with pytest.raises(ValueError):
        hub_reference(value)


def test_cli_success_with_trial_error_is_not_scored(tmp_path: Path) -> None:
    path = tmp_path / "result.json"
    path.write_text(
        json.dumps(
            {
                "stats": {
                    "n_errored_trials": 1,
                    "n_completed_trials": 1,
                    "evals": {
                        "control": {
                            "exception_stats": {"EnvironmentError": ["task"]},
                            "reward_stats": {},
                            "metrics": [{"mean": 0.0}],
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    result = summarize_job(path)
    assert result["status"] == "trial_error" and result["reward"] is None


def test_real_zero_reward_is_preserved(tmp_path: Path) -> None:
    path = tmp_path / "result.json"
    path.write_text(
        json.dumps(
            {
                "stats": {
                    "n_errored_trials": 0,
                    "n_completed_trials": 1,
                    "evals": {
                        "control": {
                            "reward_stats": {"reward": {"0.0": ["task"]}},
                            "exception_stats": {},
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    result = summarize_job(path)
    assert result["status"] == "scored" and result["reward"] == 0.0


def test_terminal_replay_does_not_change_evidence(tmp_path: Path, capsys) -> None:
    database = tmp_path / "terminal-commands.db"
    with sqlite3.connect(database) as db:
        db.execute(
            "CREATE TABLE commands (rpc_id,started_at,finished_at,request_json,"
            "result_json,error_type)"
        )
        db.execute(
            "INSERT INTO commands VALUES(1,?,?,?, ?,NULL)",
            (
                "start",
                "end",
                json.dumps({"command": "printf control", "run_id": "synthetic"}),
                json.dumps({"stdout": "control", "stderr": "", "exit_code": 0}),
            ),
        )
    before = database.read_bytes()
    assert replay(tmp_path) == 1
    assert "zero re-execution/model calls" in capsys.readouterr().out
    assert database.read_bytes() == before
