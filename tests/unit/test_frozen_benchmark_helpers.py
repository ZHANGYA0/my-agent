"""Formatting and typing fixes must not invalidate historical replay contracts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts import run_terminal_bench_authorized_envfix_v2 as authorized
from scripts import run_terminal_bench_envfix as envfix
from scripts import run_terminal_bench_envfix_v2 as envfix_v2


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("run_terminal_bench_authorized_envfix_v1.py", authorized.V1_SHA),
        ("terminal_bench_verifier_env.py", envfix.BOOTSTRAP_SHA),
        ("terminal_bench_verifier_env.py", envfix_v2.BOOTSTRAP_SHA),
    ],
)
def test_historical_helper_still_matches_callers_pinned_hash(filename: str, expected: str) -> None:
    source = Path(__file__).resolve().parents[2] / "scripts" / filename
    assert hashlib.sha256(source.read_bytes()).hexdigest() == expected


@pytest.fixture
def readiness_boundary(tmp_path: Path) -> Path:
    """Complete synthetic receipt, independent of private archives and Docker."""
    project = tmp_path / "project"
    boundary = project / "workspace/public-benchmarks/terminal-bench"
    folder = (boundary / authorized.READINESS).parent
    (folder / "logs/environment").mkdir(parents=True)
    (project / "src").mkdir()
    source = project / "src/synthetic_cpu_env.py"
    source.write_bytes(b"# synthetic prerequisite source\n")
    (folder / "commands.db").write_bytes(b"synthetic command-receipt bytes")
    (folder / "logs/environment/manifest.json").write_text('{"synthetic": true}')
    (folder / "config.json").write_text(
        json.dumps({"sha256": {"src/synthetic_cpu_env.py": envfix.digest(source)}})
    )
    (folder / "controller.json").write_text(
        json.dumps(
            {
                "status": "prerequisite_closure_passed_not_official_verifier",
                "test_script_unchanged": True,
                "own_container_stop": {"exit_code": 0},
            }
        )
    )
    proof = {
        "mode": "cpu_original_prerequisite_terminal_review_not_task_verification",
        "task_scope": "pytorch-model-cli original CPU-index closure and OS bootstrap only",
        "official_budget_seconds": 900,
        "predeclared720_second_margin_met": True,
        "prerequisite_seconds": 120,
        "model_calls": 0,
        "official_tests": 0,
        "original_results_modified": False,
        "processes": {"stdout": ""},
        "running_containers": {"stdout": ""},
        "import_result": {
            "versions": {"torch": "2.7.1+cpu", "torchvision": "0.22.1+cpu"},
            "cuda_version": None,
        },
        "controller_sha256": envfix.digest(folder / "controller.json"),
        "commands_db_sha256": envfix.digest(folder / "commands.db"),
        "bootstrap_manifest_sha256": envfix.digest(folder / "logs/environment/manifest.json"),
        "config_sha256": envfix.digest(folder / "config.json"),
    }
    (boundary / authorized.READINESS).write_text(json.dumps(proof))
    return boundary


def test_isolated_cpu_receipt_is_accepted(readiness_boundary: Path) -> None:
    receipt = authorized.validate_readiness(readiness_boundary)
    assert receipt["prerequisite_seconds"] == 120
    assert receipt["receipt_sha256"] == envfix.digest(readiness_boundary / authorized.READINESS)


@pytest.mark.parametrize("filename", ["controller.json", "commands.db", "config.json"])
def test_changed_receipt_evidence_is_rejected(readiness_boundary: Path, filename: str) -> None:
    folder = (readiness_boundary / authorized.READINESS).parent
    (folder / filename).write_bytes(b"tampered synthetic receipt")
    with pytest.raises(ValueError, match="receipt evidence changed"):
        authorized.validate_readiness(readiness_boundary)


def test_changed_prerequisite_source_is_rejected(readiness_boundary: Path) -> None:
    project = readiness_boundary.parents[2]
    (project / "src/synthetic_cpu_env.py").write_bytes(b"changed source")
    with pytest.raises(ValueError, match="prerequisite sources changed"):
        authorized.validate_readiness(readiness_boundary)


def test_receipt_with_unreviewed_model_calls_is_rejected(readiness_boundary: Path) -> None:
    path = readiness_boundary / authorized.READINESS
    proof = json.loads(path.read_text())
    proof["model_calls"] = 1
    path.write_text(json.dumps(proof))
    with pytest.raises(ValueError, match="CPU prerequisite not accepted"):
        authorized.validate_readiness(readiness_boundary)
