"""CPU prerequisite-reviewed v3 retry selection; frozen solver/v1 guards unchanged."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts import run_terminal_bench_authorized_envfix_v1 as previous
from scripts import run_terminal_bench_envfix_v2 as envfix
from scripts.prepare_terminal_bench import digest

MODE = "authorized_independent_envfix_agent_retry_v2_v3_cpu"
APPROVAL = previous.APPROVAL
inside = previous.inside
subprocess = previous.subprocess
ALLOWED_ORIGINALS = {"pytorch-model-cli": "20261020-my-agent-idle-preparation-recovery-v3"}
READINESS = "20261021-cpu-python-closure-env-v2/terminal-audit.json"
V1_SHA = "4ddef345de8685dc7d6551f01647ab7b812f9310080484f4e68cce986885014f"


def validate_readiness(boundary: Path) -> dict[str, Any]:
    """Only the reviewed CLI prerequisite; cannot authorize CUDA tasks."""
    receipt = inside(boundary / READINESS, boundary)
    proof = json.loads(receipt.read_text(encoding="utf8"))
    folder = receipt.parent
    project = boundary.resolve().parents[2]
    if (
        proof.get("mode") != "cpu_original_prerequisite_terminal_review_not_task_verification"
        or proof.get("task_scope")
        != "pytorch-model-cli original CPU-index closure and OS bootstrap only"
        or proof.get("official_budget_seconds") != 900
        or proof.get("predeclared720_second_margin_met") is not True
        or not 0 < proof.get("prerequisite_seconds", 1000) <= 720
        or proof.get("model_calls") != 0
        or proof.get("official_tests") != 0
        or proof.get("original_results_modified") is not False
    ):
        raise ValueError("Original CPU prerequisite not accepted")
    for filename, key in [
        ("controller.json", "controller_sha256"),
        ("commands.db", "commands_db_sha256"),
        ("logs/environment/manifest.json", "bootstrap_manifest_sha256"),
        ("config.json", "config_sha256"),
    ]:
        if digest(folder / filename) != proof[key]:
            raise ValueError("Prerequisite receipt evidence changed")
    config = json.loads((folder / "config.json").read_text())
    if any(
        digest(inside(project / name, project)) != sha for name, sha in config["sha256"].items()
    ):
        raise ValueError("Reviewed prerequisite sources changed")
    state = json.loads((folder / "controller.json").read_text())
    if (
        state.get("status") != "prerequisite_closure_passed_not_official_verifier"
        or state.get("test_script_unchanged") is not True
        or state.get("own_container_stop", {}).get("exit_code") != 0
    ):
        raise ValueError("Prerequisite not completed and stopped")
    if proof["processes"]["stdout"].strip() or proof["running_containers"]["stdout"].strip():
        raise ValueError("Prerequisite terminal audit not idle")
    if (
        proof["import_result"]["versions"]["torch"] != "2.7.1+cpu"
        or proof["import_result"]["versions"]["torchvision"] != "0.22.1+cpu"
    ):
        raise ValueError("Original CPU distribution mismatch")
    if proof["import_result"]["cuda_version"] is not None:
        raise ValueError("Not the original CPU closure")
    return {
        "receipt_sha256": digest(receipt),
        "prerequisite_seconds": proof["prerequisite_seconds"],
    }


def validate_selection(
    boundary: Path, proof_path: Path, tasks: list[str], output: Path
) -> dict[str, Any]:
    plan = json.loads(inside(proof_path, boundary).read_text(encoding="utf8"))
    keys = {
        "mode",
        "human_approval",
        "original_scores_modified",
        "max_new_agent_attempts_per_task",
        "intended_output",
        "readiness_receipt_sha256",
        "rows",
    }
    if set(plan) != keys:
        raise ValueError("Unknown plan fields; no answer/hint/prompt payload")
    if plan["mode"] != MODE or plan["human_approval"] != APPROVAL:
        raise ValueError("Matching explicit authorization required")
    if (
        plan["original_scores_modified"] is not False
        or plan["max_new_agent_attempts_per_task"] != 1
    ):
        raise ValueError("One independent attempt with original scores retained required")
    if (
        inside(plan["intended_output"], boundary) != output.resolve()
        or output.resolve() == boundary.resolve()
    ):
        raise ValueError("Authorization does not bind a new independent output")
    readiness = validate_readiness(boundary)
    if plan["readiness_receipt_sha256"] != readiness["receipt_sha256"]:
        raise ValueError("Authorization not bound to the reviewed environment receipt")
    rowkeys = {
        "task",
        "original_trial",
        "original_result_sha256",
        "historical_execution_files_sha256",
        "recoverability_review",
        "recoverability_review_sha256",
    }
    rows = plan["rows"]
    if any(set(row) != rowkeys for row in rows):
        raise ValueError("Unexpected row fields; no answer/oracle injection")
    if not tasks or len(set(tasks)) != len(tasks) or len({r["task"] for r in rows}) != len(rows):
        raise ValueError("Empty/duplicate selection")
    selected: list[dict[str, Any]] = []
    for task in tasks:
        if task not in ALLOWED_ORIGINALS:
            raise ValueError("This v3 CPU prerequisite does not authorize this task")
        matches = [r for r in rows if r["task"] == task]
        if len(matches) != 1:
            raise ValueError("Task not uniquely authorized")
        row = matches[0]
        trial = inside(row["original_trial"], boundary)
        expected_parent = (
            boundary / ALLOWED_ORIGINALS[task] / "tasks" / task / "jobs/trial"
        ).resolve()
        if trial.parent != expected_parent or not trial.name.startswith(task + "__"):
            raise ValueError("Real original v3 task/trial binding invalid")
        if digest(trial / "result.json") != row["original_result_sha256"]:
            raise ValueError("Original result changed")
        review = inside(row["recoverability_review"], boundary)
        if digest(review) != row["recoverability_review_sha256"]:
            raise ValueError("Original-state review changed")
        expected = {
            str(inside(p, boundary)): sha
            for p, sha in row["historical_execution_files_sha256"].items()
        }
        if not expected or not all(Path(p).is_relative_to(trial) for p in expected):
            raise ValueError("Expected history must belong to the real original trial")
        actual = {str(Path(p).resolve()) for p in envfix.execution_evidence(boundary, task)}
        if actual != set(expected) or any(digest(Path(p)) != sha for p, sha in expected.items()):
            raise ValueError("Changed/new/unreviewed Agent execution; refuse duplicate")
        if (output / "attempt-claims" / (task + ".json")).exists() or any(
            boundary.glob("2026*/attempt-claims/" + task + ".json")
        ):
            raise ValueError("A fresh attempt was already claimed; never duplicate")
        selected.append(
            {
                "task": task,
                "original_trial": str(trial),
                "historical_execution_files": sorted(actual),
            }
        )
    return {
        "proof_sha256": digest(proof_path),
        "checked_at": datetime.now(UTC).isoformat(),
        "readiness": readiness,
        "rows": selected,
    }


@contextmanager
def bound_selector() -> Generator[None]:
    old = previous.validate_selection, previous.MODE
    previous.validate_selection, previous.MODE = validate_selection, MODE
    try:
        yield
    finally:
        previous.validate_selection, previous.MODE = old


class LaunchProxy(previous.LaunchProxy):
    def Popen(self, argv: list[str], **kwargs: Any) -> subprocess.Popen[Any]:
        with bound_selector():
            return super().Popen(argv, **kwargs)


def main() -> None:
    if digest(Path(previous.__file__)) != V1_SHA:
        raise ValueError("Preserved v1 host changed")
    with bound_selector():
        previous.main()


if __name__ == "__main__":
    main()
