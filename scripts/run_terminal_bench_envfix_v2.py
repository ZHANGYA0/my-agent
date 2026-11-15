"""Version 2 continuation: actual Harbor ExecResult interface, v1 preserved.

The original serial runner is composed, not edited. Only pinned solver files and
the reviewed environment overlay are staged; unrelated working-tree files never
enter the solver. This version deliberately does not accept Agent rerun plans.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts import run_terminal_bench as original
from scripts.prepare_terminal_bench import digest

SOLVER_SHA = "039de1f52955e546e181b26a25d4531c05a40bf96c801fcb7d222a306b1c6cdf"
ADAPTER_SHA = "29817577f6b27a99a6877552379d226da342ce69be2a0c4d1283cd4398836b57"
BOOTSTRAP_SHA = "87fdba9dbe404ee85c321449fcccdc49017fb080c5d5e87dfa3beae3c281f53c"


def validate_solver(solver: Path) -> dict[str, Any]:
    if digest(solver / "manifest.json") != SOLVER_SHA:
        raise ValueError("Not the approved frozen solver manifest")
    manifest = json.loads((solver / "manifest.json").read_text(encoding="utf-8"))
    if len(manifest["files_sha256"]) != 237:
        raise ValueError("Unexpected frozen solver file count")
    for name, sha in manifest["files_sha256"].items():
        path = (solver / name).resolve()
        if not path.is_relative_to(solver) or digest(path) != sha:
            raise ValueError("Frozen solver file mismatch: " + name)
    return manifest


def execution_evidence(boundary: Path, task: str) -> list[str]:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", task):
        raise ValueError("Invalid task directory name")
    evidence: list[str] = []
    for cohort in sorted(boundary.glob("2026*")):
        directory = cohort / "tasks" / task
        for pattern in (
            "agent/native/events.jsonl",
            "agent/native/events.db",
            "agent/bridge-launch.json",
        ):
            evidence.extend(str(path) for path in directory.rglob(pattern))
    return evidence


def validate_selection(boundary: Path, proof: Path, tasks: list[str]) -> dict[str, Any]:
    data = json.loads(proof.read_text(encoding="utf-8"))
    if data.get("mode") != "candidate_selection_only_no_launch":
        raise ValueError("Only independently audited unexecuted-task selection supported")
    allowed = {row["task"] for row in data["rows"] if row["eligible_as_unexecuted"]}
    if not tasks or len(set(tasks)) != len(tasks) or not set(tasks) <= allowed:
        raise ValueError("Unknown, duplicate or unaudited task selection")
    rows = [
        {"task": task, "execution_evidence": execution_evidence(boundary, task)} for task in tasks
    ]
    if any(row["execution_evidence"] for row in rows):
        raise ValueError("A selected task already has Agent execution evidence")
    return {
        "proof_sha256": digest(proof),
        "checked_at": datetime.now(UTC).isoformat(),
        "rows": rows,
    }


def stage_sources(project: Path, solver: Path, target: Path) -> dict[str, Any]:
    manifest = validate_solver(solver)
    target.mkdir(exist_ok=False)
    for name in manifest["files_sha256"]:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(solver / name, destination)
    shutil.copyfile(solver / "manifest.json", target / "manifest.json")
    validate_solver(target)
    overlay = target.parent / "environment-overlay"
    overlay.mkdir(exist_ok=False)
    for source, expected in (
        (project / "integrations/harbor_envfix_verifier_v2.py", ADAPTER_SHA),
        (project / "scripts/terminal_bench_verifier_env.py", BOOTSTRAP_SHA),
    ):
        if digest(source) != expected:
            raise ValueError("Reviewed environment helper changed: " + str(source))
        shutil.copyfile(source, overlay / source.name)
    payload = {"files_sha256": {path.name: digest(path) for path in overlay.iterdir()}}
    (overlay / "manifest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return {"path": str(target), "files": 237, "consistent": True, "source": str(solver)}


def adapt_argv(argv: list[str], solver: Path, overlay: Path) -> list[str]:
    expected = ["wsl", "-d", "Ubuntu", "--exec", "env", "PYTHONPATH=" + original.linux_path(solver)]
    if argv[:6] != expected or argv[6:8] != [original.HARBOR, "run"]:
        raise ValueError("Unexpected Harbor launch; refusing to adapt")
    if "integrations.harbor_agent:MyAgent" not in argv or "oracle" in argv:
        raise ValueError("Only the unchanged frozen MyAgent is supported")
    result = [
        "wsl",
        "-d",
        "Ubuntu",
        "--cd",
        original.linux_path(solver),
        "--exec",
        "env",
        "PYTHONPATH=" + original.linux_path(overlay) + ":" + original.linux_path(solver),
        *argv[6:],
        "--verifier",
        "harbor_envfix_verifier_v2:EnvironmentPreparedVerifier",
        "--verifier-kwarg",
        "bootstrap_path=" + original.linux_path(overlay / "terminal_bench_verifier_env.py"),
        "--verifier-kwarg",
        "bootstrap_sha256=" + BOOTSTRAP_SHA,
    ]
    return result


class LaunchProxy:
    """Module-local proxy: image/journal subprocess calls remain untouched."""

    def __init__(
        self, boundary: Path, proof: Path, tasks: list[str], solver: Path, output: Path
    ) -> None:
        self.boundary, self.proof, self.tasks = boundary, proof, tasks
        self.solver, self.output = solver, output

    def Popen(self, argv: list[str], **kwargs: Any) -> subprocess.Popen[Any]:
        task = Path(argv[argv.index("-p") + 1]).name
        if task not in self.tasks:
            raise ValueError("Unexpected task at launch")
        check = validate_selection(self.boundary, self.proof, [task])
        validate_solver(self.solver)
        overlay = self.output / "environment-overlay"
        for name, sha in json.loads((overlay / "manifest.json").read_text())[
            "files_sha256"
        ].items():
            if digest(overlay / name) != sha:
                raise ValueError("Staged environment overlay changed")
        argv[:] = adapt_argv(argv, self.solver, overlay)
        receipt = {"argv": argv, "selection": check, "started_at": datetime.now(UTC).isoformat()}
        with (self.output / "actual-launches.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(receipt) + "\n")
        return subprocess.Popen(argv, **kwargs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "output", "solver-snapshot", "selection-proof", "storage-guard-path"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--task", action="append", required=True)
    parser.add_argument(
        "--check-only", action="store_true", help="Stage evidence only, zero models/images"
    )
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    boundary = project / "workspace/public-benchmarks/terminal-bench"
    output, solver = args.output.resolve(), args.solver_snapshot.resolve()
    if output == boundary or not output.is_relative_to(boundary) or output.exists():
        raise ValueError("A new independent benchmark output is required")
    if not solver.is_relative_to(boundary):
        raise ValueError("Solver must be in the benchmark workspace")
    validate_solver(solver)
    selection = validate_selection(boundary, args.selection_proof, args.task)
    metadata = {
        "experiment_kind": "unexecuted_continuation_verifier_environment_variant",
        "original_scores_modified": False,
        "selection": selection,
        "solver_sha256": SOLVER_SHA,
        "adapter_sha256": ADAPTER_SHA,
        "bootstrap_sha256": BOOTSTRAP_SHA,
        "official_budgets_unchanged": True,
        "check_only": args.check_only,
        "started_at": datetime.now(UTC).isoformat(),
    }

    def scoped_snapshot(_project: Path, target: Path) -> dict[str, Any]:
        snapshot = stage_sources(project, solver, target)
        (output / "environment-experiment.json").write_text(
            json.dumps(metadata, indent=2), encoding="utf-8"
        )
        return snapshot

    if args.check_only:
        output.mkdir(exist_ok=False)
        scoped_snapshot(project, output / "source-snapshot")
        print(json.dumps({"status": "staged_no_launch", "model_calls": 0, "tasks": args.task}))
        return
    old_snapshot, old_subprocess, old_argv = original.source_snapshot, original.subprocess, sys.argv
    original.source_snapshot = scoped_snapshot
    original.subprocess = LaunchProxy(boundary, args.selection_proof, args.task, solver, output)
    sys.argv = [str(original.__file__), "--mode", "agent"]
    for name in ("dataset", "output", "solver-snapshot", "storage-guard-path"):
        sys.argv += ["--" + name, str(getattr(args, name.replace("-", "_")))]
    for task in args.task:
        sys.argv += ["--task", task]
    try:
        original.main()
    finally:
        original.source_snapshot, original.subprocess, sys.argv = (
            old_snapshot,
            old_subprocess,
            old_argv,
        )


if __name__ == "__main__":
    main()
