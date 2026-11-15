"""Record a local Terminal-Bench preflight, without models, containers or uploads.

The output is an evidence package, not a benchmark score. Source and command
records are retained even when Docker is unavailable. Replay never executes work.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import time
import tomllib
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def task_inventory(dataset: Path) -> list[dict[str, Any]]:
    """Read task configuration only, not solutions, tests or reference answers."""
    records: list[dict[str, Any]] = []
    for path in sorted((dataset / "tasks").glob("*/task.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        records.append(
            {
                "directory": path.parent.name,
                "name": data.get("task", {}).get("name", path.parent.name),
                "configuration_sha256": digest(path),
                "category": data.get("metadata", {}).get("category"),
                "difficulty": data.get("metadata", {}).get("difficulty"),
                "agent_timeout_sec": data.get("agent", {}).get("timeout_sec"),
                "verifier_timeout_sec": data.get("verifier", {}).get("timeout_sec"),
                "environment": {
                    key: data.get("environment", {}).get(key)
                    for key in (
                        "docker_image",
                        "cpus",
                        "memory_mb",
                        "storage_mb",
                        "gpus",
                        "allow_internet",
                    )
                },
            }
        )
    if not records:
        raise ValueError("No official task configurations found.")
    if len({item["name"] for item in records}) != len(records):
        raise ValueError("Task names must be unique.")
    return records


def source_snapshot(project: Path, target: Path) -> dict[str, Any]:
    paths = [
        path
        for directory in ("src", "scripts", "integrations")
        for path in (project / directory).rglob("*")
        if path.is_file() and path.suffix in {".py", ".md"}
    ]
    paths += [project / "pyproject.toml", project / "uv.lock"]
    before = {path.relative_to(project).as_posix(): digest(path) for path in sorted(paths)}
    target.mkdir(exist_ok=False)
    for path in paths:
        destination = target / path.relative_to(project)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
    consistent = all(
        digest(project / name) == sha == digest(target / name) for name, sha in before.items()
    )
    payload = {"files_sha256": before, "source_unchanged_during_copy": consistent}
    (target / "manifest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return {"path": str(target), "files": len(before), "consistent": consistent}


def capture_startup_evidence(source: Path, target: Path) -> dict[str, Any]:
    """Keep the specific startup-failure lines, not unrelated Docker account telemetry."""
    markers = (
        "backend cancelling with error",
        "backend crashed, dumping error",
        "starting services: initializing Ingest server",
    )
    with source.open(encoding="utf-8", errors="replace") as stream:
        lines = deque(
            (line for line in stream if any(value in line for value in markers)), maxlen=20
        )
    target.write_text("".join(lines), encoding="utf-8")
    return {
        "source": str(source),
        "saved_excerpt": str(target),
        "matching_lines": len(lines),
        "excerpt_sha256": digest(target),
        "boundary": "Selected matching lines, not the complete log or a proved OS root cause.",
    }


class CommandJournal:
    """Full bounded-lifetime diagnostics; never pass secrets in command arguments."""

    def __init__(self, path: Path) -> None:
        self.path = path
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TABLE commands (
                sequence INTEGER PRIMARY KEY, name TEXT, started_at TEXT,
                duration_seconds REAL, argv TEXT, exit_code INTEGER,
                timed_out INTEGER, stdout BLOB, stderr BLOB, error_type TEXT
            )""")

    def run(self, name: str, argv: list[str], *, timeout: float = 20) -> dict[str, Any]:
        started = datetime.now(UTC).isoformat()
        tick = time.monotonic()
        timed_out = False
        error_type = None
        code: int | None = None
        stdout, stderr = b"", b""
        try:
            result = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
            code, stdout, stderr = result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired as error:
            timed_out = True
            error_type = type(error).__name__
            stdout, stderr = error.stdout or b"", error.stderr or b""
        except OSError as error:
            error_type = type(error).__name__
        duration = time.monotonic() - tick
        with sqlite3.connect(self.path) as db:
            cursor = db.execute(
                "INSERT INTO commands VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                (
                    name,
                    started,
                    duration,
                    json.dumps(argv),
                    code,
                    int(timed_out),
                    stdout,
                    stderr,
                    error_type,
                ),
            )
            sequence = cursor.lastrowid
        return {
            "sequence": sequence,
            "name": name,
            "exit_code": code,
            "timed_out": timed_out,
            "error_type": error_type,
            "stdout": stdout.decode("utf-8", "replace"),
            "stderr": stderr.decode("utf-8", "replace"),
            "duration_seconds": duration,
        }


def replay(database: Path) -> None:
    """Display recorded facts only, without rerunning commands or a model."""
    uri = f"file:{database.resolve().as_posix()}?mode=ro"
    with sqlite3.connect(uri, uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        for row in db.execute("SELECT * FROM commands ORDER BY sequence"):
            print(f"\n#{row[0]} {row[1]} exit={row[5]} timeout={bool(row[6])}")
            print("argv:", row[4])
            print("stdout:\n" + bytes(row[7]).decode("utf-8", "replace"))
            print("stderr:\n" + bytes(row[8]).decode("utf-8", "replace"))


def prepare(args: argparse.Namespace) -> dict[str, Any]:
    project = args.project.resolve()
    output = args.output.resolve()
    boundary = (project / "workspace/public-benchmarks/terminal-bench").resolve()
    if output == boundary or not output.is_relative_to(boundary):
        raise ValueError("Output must be a new directory inside the benchmark workspace.")
    output.mkdir(parents=True, exist_ok=False)
    journal = CommandJournal(output / "commands.db")
    dataset = args.dataset.resolve()
    inventory = task_inventory(dataset)
    (output / "task-inventory.json").write_text(
        json.dumps(inventory, indent=2),
        encoding="utf-8",
    )
    git_commit = journal.run(
        "official_dataset_commit", ["git", "-C", str(dataset), "rev-parse", "HEAD"]
    )
    git_status = journal.run(
        "official_dataset_status", ["git", "-C", str(dataset), "status", "--porcelain"]
    )
    docker = journal.run(
        "docker_engine", ["docker", "info", "--format", "{{json .ServerVersion}}"], timeout=15
    )
    probe = (
        "import importlib.metadata,json,pathlib,tomllib; "
        "from harbor.models.task.config import TaskConfig; "
        "paths=sorted(pathlib.Path(__import__('sys').argv[1]).glob('*/task.toml')); "
        "accepted=[TaskConfig.model_validate(tomllib.loads(p.read_text())) for p in paths]; "
        "print(json.dumps({'harbor':importlib.metadata.version('harbor'),"
        "'validated_tasks':len(accepted)}))"
    )
    task_path = dataset / "tasks"
    if os.name == "nt":
        task_path_text = "/mnt/" + task_path.drive[0].lower() + task_path.as_posix()[2:]
        command = [
            "wsl",
            "-d",
            args.distribution,
            "--",
            args.harbor_python,
            "-c",
            probe,
            task_path_text,
        ]
    else:
        command = [args.harbor_python, "-c", probe, str(task_path)]
    harbor = journal.run("harbor_schema_validation", command, timeout=45)
    package_probe = (
        "import importlib.metadata,json,platform; "
        "print(json.dumps({'python':platform.python_version(),'platform':platform.platform(),"
        "'packages':{d.metadata['Name']:d.version for d in importlib.metadata.distributions()}}))"
    )
    package_command = (
        ["wsl", "-d", args.distribution, "--", args.harbor_python]
        if os.name == "nt"
        else [args.harbor_python]
    )
    packages = journal.run(
        "harbor_environment_versions", [*package_command, "-c", package_probe], timeout=20
    )
    schema = None
    if harbor["exit_code"] == 0:
        schema = json.loads(harbor["stdout"])
    snapshot = source_snapshot(project, output / "source-snapshot")
    startup_evidence = None
    if args.docker_log is not None:
        startup_evidence = capture_startup_evidence(
            args.docker_log, output / "docker-startup-excerpt.txt"
        )
    ready = (
        docker["exit_code"] == 0
        and bool(docker["stdout"].strip('"\r\n '))
        and schema is not None
        and schema["validated_tasks"] == len(inventory)
        and git_status["exit_code"] == 0
        and not git_status["stdout"].strip()
        and snapshot["consistent"]
    )
    result = {
        "schema_version": 1,
        "benchmark": "Terminal-Bench 2.1",
        "status": "environment_ready_adapter_pending" if ready else "preflight_blocked",
        "created_at": datetime.now(UTC).isoformat(),
        "official_dataset_commit": git_commit["stdout"].strip(),
        "official_dataset_clean": git_status["exit_code"] == 0 and not git_status["stdout"].strip(),
        "tasks_discovered": len(inventory),
        "harbor_validation": schema,
        "model_provider_intended": "deepseek",
        "model_intended": "deepseek-v4.1-flash",
        "model_calls": 0,
        "oracle_trials_executed": 0,
        "my_agent_trials_executed": 0,
        "benchmark_score": None,
        "official_leaderboard_submission": False,
        "docker_engine_ready": docker["exit_code"] == 0 and bool(docker["stdout"].strip('"\r\n ')),
        "custom_agent_adapter_implemented": False,
        "source_snapshot": snapshot,
        "command_journal": str(journal.path),
        "checks": [git_commit, git_status, docker, harbor, packages],
        "docker_startup_evidence": startup_evidence,
        "disk_free_bytes": shutil.disk_usage(output).free,
        "replay_semantics": "Read-only diagnostic event display, not re-execution.",
    }
    (output / "manifest.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return {
        key: result[key]
        for key in (
            "status",
            "tasks_discovered",
            "harbor_validation",
            "docker_engine_ready",
            "model_calls",
            "benchmark_score",
            "custom_agent_adapter_implemented",
        )
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--distribution", default="Ubuntu")
    parser.add_argument("--harbor-python")
    parser.add_argument("--docker-log", type=Path)
    args = parser.parse_args()
    if args.replay is not None:
        replay(args.replay)
        return
    if args.dataset is None or args.output is None or not args.harbor_python:
        parser.error("--dataset, --output and --harbor-python are required for preflight")
    print(json.dumps(prepare(args)))


if __name__ == "__main__":
    main()
