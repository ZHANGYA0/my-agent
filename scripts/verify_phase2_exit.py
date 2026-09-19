"""Run the frozen Phase 2 real-task suite twice and save redacted exit evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET = PROJECT_ROOT / "tests" / "evals" / "phase2_exit_cases_v1.json"


def run_suite(output_directory: Path) -> bool:
    if output_directory.exists():
        raise FileExistsError(f"Exit evidence directory already exists: {output_directory}")
    output_directory.mkdir(parents=True)
    dataset_bytes = DATASET.read_bytes()
    document = cast(dict[str, Any], json.loads(dataset_bytes))
    cases = cast(list[dict[str, Any]], document["cases"])
    required_rounds = int(document["required_consecutive_rounds"])
    round_results: list[dict[str, object]] = []

    for round_number in range(1, required_rounds + 1):
        case_results: list[dict[str, object]] = []
        for case in cases:
            task_id = str(case["task_id"])
            verifier = PROJECT_ROOT / "scripts" / str(case["verifier"])
            case_directory = output_directory / f"round-{round_number}" / task_id
            try:
                completed = subprocess.run(
                    [
                        sys.executable,
                        str(verifier),
                        "--output-directory",
                        str(case_directory),
                    ],
                    cwd=PROJECT_ROOT,
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=600,
                )
                evidence_path = case_directory / "verification.json"
                evidence: dict[str, Any] = {}
                if evidence_path.is_file():
                    evidence = cast(
                        dict[str, Any],
                        json.loads(evidence_path.read_text(encoding="utf-8")),
                    )
                passed = completed.returncode == 0 and evidence.get("passed") is True
                failure = (
                    None
                    if passed
                    else f"verifier exited with code {completed.returncode}; inspect child evidence"
                )
            except subprocess.TimeoutExpired:
                passed = False
                failure = "verification timed out"
            case_results.append(
                {
                    "task_id": task_id,
                    "passed": passed,
                    "failure": failure,
                    "evidence": str(
                        (case_directory / "verification.json").relative_to(output_directory)
                    ),
                }
            )
        round_passed = all(bool(item["passed"]) for item in case_results)
        result: dict[str, object] = {
            "round": round_number,
            "passed": round_passed,
            "cases": case_results,
        }
        round_results.append(result)
        round_path = output_directory / f"round-{round_number}.json"
        round_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    passed = len(round_results) == required_rounds and all(
        bool(item["passed"]) for item in round_results
    )
    report: dict[str, object] = {
        "schema_version": 1,
        "verified_at": datetime.now(UTC).isoformat(),
        "dataset_id": str(document["dataset_id"]),
        "dataset_version": int(document["dataset_version"]),
        "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
        "provider": "deepseek",
        "required_consecutive_rounds": required_rounds,
        "rounds": round_results,
        "passed": passed,
        "skipped": [
            "public SearXNG compatibility: no external endpoint configured",
            "Docker container backend: unchanged and daemon unavailable",
            "PostgreSQL adapter: unchanged and no test URL configured",
            "OpenAI and Anthropic cloud providers: credentials unavailable",
            "equivalent ChatGPT or Claude product comparison: not collected",
        ],
    }
    (output_directory / "exit-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return passed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-directory", type=Path)
    return parser.parse_args()


def main() -> None:
    arguments = parse_args()
    configured = cast(Path | None, arguments.output_directory)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_directory = (
        configured.resolve()
        if configured is not None
        else PROJECT_ROOT / "workspace" / "phase2-exit" / timestamp
    )
    raise SystemExit(0 if run_suite(output_directory) else 1)


if __name__ == "__main__":
    main()
