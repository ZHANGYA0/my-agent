"""Serial, local Terminal-Bench runs with immutable sources and complete records.

No reference solution is read into the solver. The official oracle is an explicit
separate control mode. This runner never uploads, changes scoring or prunes data.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.cache_terminal_bench_image import cache_image
from scripts.prepare_terminal_bench import CommandJournal, digest, source_snapshot, task_inventory

DATASET_COMMIT = "7131e4375048a0e408a8fb404b5f499d726b695b"
HARBOR = "/home/iqiyi-zhangyao/.local/share/my-agent/terminal-bench-venv/bin/harbor"
MINIMUM_FREE_BYTES = 8 * 1024**3


def storage_guard_snapshot(paths: list[Path]) -> dict[str, Any]:
    """Apply the existing free-space floor to every explicitly scoped storage path."""
    checks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in paths:
        resolved = str(path.resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            free = shutil.disk_usage(path).free
            checks.append(
                {
                    "path": resolved,
                    "free_bytes": free,
                    "minimum_free_bytes": MINIMUM_FREE_BYTES,
                    "passed": free >= MINIMUM_FREE_BYTES,
                }
            )
        except OSError as error:
            checks.append(
                {
                    "path": resolved,
                    "free_bytes": None,
                    "minimum_free_bytes": MINIMUM_FREE_BYTES,
                    "passed": False,
                    "error_type": type(error).__name__,
                }
            )
    return {
        "checked_at": datetime.now(UTC).isoformat(),
        "passed": all(row["passed"] for row in checks),
        "checks": checks,
    }


def linux_path(path: Path) -> str:
    path = path.resolve()
    if not path.drive:
        return path.as_posix()
    return "/mnt/" + path.drive[0].lower() + path.as_posix()[2:]


def summarize_job(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"status": "job_result_missing", "reward": None}
    data = json.loads(path.read_text(encoding="utf-8"))
    stats = data["stats"]
    result: dict[str, Any] = {
        "status": "unscored",
        "reward": None,
        "n_errors": stats["n_errored_trials"],
        "n_completed": stats["n_completed_trials"],
        "job_result": str(path),
    }
    for evaluation in stats.get("evals", {}).values():
        result["exception_stats"] = evaluation.get("exception_stats", {})
        rewards = evaluation.get("reward_stats", {}).get("reward", {})
        if len(rewards) == 1:
            result.update(status="scored", reward=float(next(iter(rewards))))
    if stats["n_errored_trials"]:
        result["status"] = "trial_error"
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=["oracle", "agent"], required=True)
    parser.add_argument("--task", action="append", default=[])
    parser.add_argument("--exclude-task", action="append", default=[])
    parser.add_argument(
        "--solver-snapshot",
        type=Path,
        help="Reuse a verified solver snapshot from an earlier accepted run",
    )
    parser.add_argument(
        "--storage-guard-path",
        type=Path,
        action="append",
        default=[],
        help="Actual Docker data storage path; preserve the existing 8 GiB floor",
    )
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    boundary = project / "workspace/public-benchmarks/terminal-bench"
    if output == boundary or not output.is_relative_to(boundary):
        raise ValueError("Output must be a new directory in the benchmark workspace")
    output.mkdir(parents=True, exist_ok=False)
    journal = CommandJournal(output / "preflight.db")
    dataset = args.dataset.resolve()
    for name, argv in [
        (
            "dataset_commit",
            [
                "wsl",
                "-d",
                "Ubuntu",
                "--exec",
                "git",
                "-C",
                linux_path(dataset),
                "rev-parse",
                "HEAD",
            ],
        ),
        (
            "dataset_status",
            [
                "wsl",
                "-d",
                "Ubuntu",
                "--exec",
                "git",
                "-C",
                linux_path(dataset),
                "status",
                "--porcelain",
            ],
        ),
        (
            "script_eol",
            [
                "wsl",
                "-d",
                "Ubuntu",
                "--exec",
                "git",
                "-C",
                linux_path(dataset),
                "ls-files",
                "--eol",
                "tasks/**/*.sh",
            ],
        ),
        (
            "wsl_engine",
            [
                "wsl",
                "-d",
                "Ubuntu",
                "--exec",
                "docker",
                "info",
                "--format",
                "{{json .ServerVersion}}",
            ],
        ),
        ("wsl_compose", ["wsl", "-d", "Ubuntu", "--exec", "docker", "compose", "version"]),
    ]:
        check = journal.run(name, argv, timeout=30)
        if (
            check["exit_code"] != 0
            or (name == "dataset_commit" and check["stdout"].strip() != DATASET_COMMIT)
            or (name == "dataset_status" and check["stdout"].strip())
            or (name == "script_eol" and "w/crlf" in check["stdout"])
        ):
            raise RuntimeError("Preflight failed: " + name)
    inventory = task_inventory(dataset)
    journal.run(
        "native_dependency_versions",
        [
            sys.executable,
            "-c",
            "import importlib.metadata as m,json,platform; "
            "print(json.dumps({'python':platform.python_version(),"
            "'packages':{d.metadata['Name']:d.version for d in m.distributions()}}))",
        ],
        timeout=20,
    )
    journal.run(
        "harbor_version", ["wsl", "-d", "Ubuntu", "--exec", HARBOR, "--version"], timeout=20
    )
    names = [item["directory"] for item in inventory]
    if args.task:
        if set(args.task) - set(names) or len(args.task) != len(set(args.task)):
            raise ValueError("Unknown or duplicate task selection")
        names = list(args.task)
    if set(args.exclude_task) - set(names):
        raise ValueError("Unknown task exclusion")
    names = [name for name in names if name not in args.exclude_task]
    snapshot = source_snapshot(project, output / "source-snapshot")
    if not snapshot["consistent"]:
        raise RuntimeError("Source changed during snapshot")
    solver_source = output / "source-snapshot"
    if args.solver_snapshot is not None:
        solver_source = args.solver_snapshot.resolve()
        if not solver_source.is_relative_to(boundary):
            raise ValueError("Solver snapshot must belong to this benchmark workspace")
        frozen = json.loads((solver_source / "manifest.json").read_text(encoding="utf-8"))
        for name, expected in frozen["files_sha256"].items():
            target = (solver_source / name).resolve()
            if not target.is_relative_to(solver_source) or digest(target) != expected:
                raise RuntimeError("Solver snapshot no longer matches recorded hashes")
    manifest: dict[str, Any] = {
        "benchmark": "Terminal-Bench 2.1",
        "mode": args.mode,
        "dataset_commit": DATASET_COMMIT,
        "status": "running",
        "started_at": datetime.now(UTC).isoformat(),
        "tasks_selected": names,
        "tasks_excluded": args.exclude_task,
        "source_snapshot": snapshot,
        "provider": "deepseek" if args.mode == "agent" else None,
        "solver_source_snapshot": str(solver_source),
        "solver_snapshot_manifest_sha256": digest(solver_source / "manifest.json"),
        "model": "deepseek-v4.1-flash" if args.mode == "agent" else None,
        "concurrency": 1,
        "attempts_per_task": 1,
        "timeout_multiplier": 1,
        "upload": False,
        "task_results": [],
        "pending_tasks": names[:],
    }
    path = output / "manifest.json"

    def save() -> None:
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        temporary.replace(path)
        with (output / "progress.jsonl").open("a", encoding="utf-8") as history:
            history.write(json.dumps(manifest) + "\n")

    save()
    errors = 0
    for number, name in enumerate(names):
        guard = storage_guard_snapshot([output, *args.storage_guard_path])
        manifest["storage_guard"] = guard
        if not guard["passed"]:
            manifest["status"] = "stopped_disk_guard"
            break
        task_output = output / "tasks" / name
        task_output.mkdir(parents=True)
        record: dict[str, Any] = {
            "task": name,
            "status": "preparing_image",
            "started_at": datetime.now(UTC).isoformat(),
        }
        manifest["task_results"].append(record)
        save()
        try:
            image = cache_image(dataset / "tasks" / name / "task.toml", task_output / "image")
            if image["status"] != "verified_cached":
                raise RuntimeError("Task image not cached with verified identity")
            guard = storage_guard_snapshot([output, *args.storage_guard_path])
            manifest["storage_guard"] = guard
            if not guard["passed"]:
                record.update(
                    status="preparation_error",
                    error_type="StorageGuardError",
                    error="Storage floor crossed after image preparation; Agent not started",
                    reward=None,
                    finished_at=datetime.now(UTC).isoformat(),
                )
                manifest["status"] = "stopped_disk_guard"
                manifest["pending_tasks"] = names[number:]
                save()
                break
            argv = [
                "wsl",
                "-d",
                "Ubuntu",
                "--exec",
                "env",
                "PYTHONPATH=" + linux_path(solver_source),
                HARBOR,
                "run",
                "-p",
                linux_path(dataset / "tasks" / name),
                "-o",
                linux_path(task_output / "jobs"),
                "--job-name",
                "trial",
                "-n",
                "1",
                "-k",
                "1",
            ]
            if args.mode == "oracle":
                argv.extend(["-a", "oracle"])
            else:
                argv.extend(
                    [
                        "-a",
                        "integrations.harbor_agent:MyAgent",
                        "-m",
                        "deepseek-v4.1-flash",
                        "--ak",
                        "windows_python=" + linux_path(project / ".venv/Scripts/python.exe"),
                        "--ak",
                        "runner_path="
                        + (solver_source / "scripts/run_terminal_bench_agent.py").as_posix(),
                    ]
                )
            record.update(status="running", argv=argv)
            save()
            with (
                (task_output / "stdout.txt").open("xb") as stdout,
                (task_output / "stderr.txt").open("xb") as stderr,
            ):
                child = subprocess.Popen(argv, stdout=stdout, stderr=stderr)
                record["pid"] = child.pid
                save()
                code = child.wait()
            record.update(exit_code=code)
            record.update(summarize_job(task_output / "jobs/trial/result.json"))
            errors = errors + 1 if record["status"] != "scored" else 0
        except Exception as error:
            record.update(
                status="preparation_error",
                error_type=type(error).__name__,
                error=str(error),
                reward=None,
            )
            errors += 1
        record["finished_at"] = datetime.now(UTC).isoformat()
        manifest["pending_tasks"] = names[number + 1 :]
        save()
        print(json.dumps(record), flush=True)
        if errors >= 3:
            manifest["status"] = "stopped_consecutive_environment_or_runtime_errors"
            break
    else:
        manifest["status"] = "finished"
    manifest["finished_at"] = datetime.now(UTC).isoformat()
    manifest["scored_tasks"] = sum(row["status"] == "scored" for row in manifest["task_results"])
    manifest["passed_tasks"] = sum(row.get("reward") == 1 for row in manifest["task_results"])
    save()
    print(
        json.dumps(
            {
                key: manifest[key]
                for key in (
                    "status",
                    "scored_tasks",
                    "passed_tasks",
                    "pending_tasks",
                )
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
