"""Verifier-only environment cohort; no LLM, oracle, answer edits or old score writes."""
# Chinese report text intentionally uses Chinese punctuation.
# ruff: noqa: RUF001

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, cast

from scripts.prepare_terminal_bench import CommandJournal
from scripts.run_terminal_bench import DATASET_COMMIT, storage_guard_snapshot

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "workspace/public-benchmarks/terminal-bench"
DOCKER = "D:/AgentRuntime/Docker/app/resources/bin/docker.exe"
DATA = Path("D:/AgentRuntime/Docker/data-ui-20261020/DockerDesktopWSL")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pytest_evidence(stdout: str, raw_reward: str | None) -> dict[str, Any]:
    counts = re.findall(r"collected (\d+) items?", stdout)
    collected = int(counts[-1]) if counts else None
    collection_error = "ERROR collecting" in stdout or "error during collection" in stdout
    valid = collected is not None and collected > 0 and not collection_error
    reward = float(raw_reward.strip()) if raw_reward and raw_reward.strip() in {"0", "1"} else None
    return {
        "original_script_reward": reward,
        "pytest_collected": collected,
        "pytest_collection_error": collection_error,
        "correctness_tests_started": valid,
        "boundary": "Raw script reward is retained even if collection/dependencies failed.",
    }


def report_text(manifest: dict[str, Any]) -> str:
    lines = [
        "# Terminal-Bench 验证环境修复后独立复验",
        "",
        "仅恢复原交付物并运行原官方验证器，不调用模型、不更改答案或覆盖原成绩。",
        "本批次不是新的 Agent 准确率；原运行超时等异常继续保留。",
        "",
        f"状态：{manifest['status']}；模型调用：0。",
        "",
        "| 题目 | 原reward | 原运行异常 | 新验证器raw reward | 正确性测试已启动 | 复验状态 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in manifest.get("results", []):
        original = cast(dict[str, Any], row.get("original_reward") or {}).get("reward")
        lines.append(
            f"| {row['task']} | {original} | {row.get('original_exception')} | "
            f"{row.get('original_script_reward')} | {row.get('correctness_tests_started')} | "
            f"{row['status']} |"
        )
    lines.extend(
        [
            "",
            "环境准备失败/测试收集失败不冒充答案错误；"
            "原脚本即使写0也保留raw reward和有效性两个字段。",
            "每题目录保存官方验证stdout/stderr、环境依赖清单及版本/包哈希；commands.db保存完整命令回执。",
            "manifest.json保留原trial链接、交付物证明/校验、原镜像身份、原测试脚本哈希及总预算。",
            "",
        ]
    )
    return "\n".join(lines)


def validate_artifacts(files: list[dict[str, Any]]) -> None:
    if not files:
        raise ValueError(
            "Cannot replay a task without observed/reliably recovered original artifacts"
        )
    for item in files:
        target = PurePosixPath(item["target"])
        if (
            target == PurePosixPath("/app")
            or not target.is_relative_to("/app")
            or ".." in target.parts
        ):
            raise ValueError("Restoration is restricted to the task /app directory")
        source = Path(item["source"]).resolve()
        if not source.is_relative_to(BASE) or digest(source) != item["sha256"]:
            raise ValueError("Artifact boundary or original bytes hash mismatch")
        if item["provenance"] not in {
            "saved_original_hash_verified",
            "captured_edits_original_md5_verified",
        }:
            raise ValueError("Unverified reconstructions cannot enter a verifier-only cohort")
        proof_path = Path(item["proof"]).resolve()
        if not proof_path.is_relative_to(BASE):
            raise ValueError("Provenance outside benchmark records")
        if item["provenance"] == "saved_original_hash_verified":
            with sqlite3.connect(proof_path.as_uri() + "?mode=ro", uri=True) as db:
                raw = db.execute(
                    "SELECT stdout FROM commands WHERE sequence=?", (item["proof_sequence"],)
                ).fetchone()
            if not raw:
                raise ValueError("Missing original copy/hash receipt")
            observed = raw[0].decode() if isinstance(raw[0], bytes) else raw[0]
            if not re.search(
                r"(?m)^" + re.escape(item["sha256"]) + r"\s+" + re.escape(item["target"]) + r"$",
                observed,
            ):
                raise ValueError("Original container hash receipt does not match artifact")
        else:
            proof = json.loads(proof_path.read_text())
            database = Path(proof["original_commands_db"]).resolve()
            if not database.is_relative_to(BASE):
                raise ValueError("Original trace outside benchmark records")
            with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
                raw = db.execute(
                    "SELECT result_json FROM commands WHERE rpc_id=?",
                    (proof["original_checksum_rpc"],),
                ).fetchone()
            expected = hashlib.md5(source.read_bytes(), usedforsecurity=False).hexdigest()
            observed = json.loads(raw[0]).get("stdout", "") if raw and raw[0] else ""
            if (
                proof["recovered_sha256"] != item["sha256"]
                or proof["target"] != item["target"]
                or not re.search(
                    r"(?m)^" + expected + r"\s+" + re.escape(item["target"]) + r"$", observed
                )
            ):
                raise ValueError("Reconstruction does not match original final checksum trace")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    blocker = json.loads(Path(plan["wait_for_baseline_manifest"]).read_text())
    if blocker.get("status") == "running":
        print(
            json.dumps(
                {"status": "deferred_original_baseline_running", "no_containers_started": True}
            )
        )
        return
    if blocker.get("status") not in {
        "finished",
        "stopped_consecutive_environment_or_runtime_errors",
        "stopped_disk_guard",
        "stopped_for_environment_policy_change",
    }:
        raise RuntimeError("Original baseline has an unreviewed termination state")
    output = args.output.resolve()
    if output == BASE or not output.is_relative_to(BASE):
        raise ValueError("Separate new benchmark output directory required")
    for task in plan["tasks"]:
        validate_artifacts(task["artifacts"])
    output.mkdir(parents=True, exist_ok=False)
    journal = CommandJournal(output / "commands.db")
    manifest: dict[str, Any] = {
        "mode": "verifier_only_environment_reverification",
        "original_scores_modified": False,
        "model_calls": 0,
        "status": "preflight",
        "started_at": datetime.now(UTC).isoformat(),
        "plan_sha256": digest(args.plan),
        "results": [],
    }

    def save() -> None:
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (output / "README.md").write_text(report_text(manifest), encoding="utf-8")

    def checked(label: str, argv: list[str], timeout: float = 20) -> dict[str, Any]:
        response = journal.run(label, argv, timeout=timeout)
        if response["exit_code"] != 0 or response["timed_out"]:
            raise RuntimeError(f"Verifier environment operation failed: {label}")
        return response

    save()
    dataset = Path(plan["dataset"]).resolve()
    if not dataset.is_relative_to(BASE):
        raise ValueError("Dataset outside benchmark workspace")
    commit = checked("dataset-identity", ["git", "-C", str(dataset), "rev-parse", "HEAD"])[
        "stdout"
    ].strip()
    if commit != DATASET_COMMIT:
        raise ValueError("Official dataset commit mismatch")
    if checked("dataset-clean", ["git", "-C", str(dataset), "status", "--porcelain"])[
        "stdout"
    ].strip():
        raise ValueError("Official dataset has unrecorded changes")
    active = checked("active-container-barrier", [DOCKER, "ps", "--format", "{{.Names}}"])["stdout"]
    if any("__env-" in name for name in active.splitlines()):
        raise RuntimeError("Formal task container active; no parallel verifier cohort")
    guard = storage_guard_snapshot([output, DATA])
    manifest["storage_guard"] = guard
    if not guard["passed"]:
        raise RuntimeError("Original 8 GiB storage safety floor not met")
    bootstrap = output / "verifier_env.py"
    shutil.copyfile(ROOT / "scripts/terminal_bench_verifier_env.py", bootstrap)
    manifest["bootstrap_sha256"] = digest(bootstrap)
    for ordinal, task in enumerate(plan["tasks"], 1):
        name = task["task"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]+", name):
            raise ValueError("Invalid task identity")
        directory = dataset / "tasks" / name
        config = tomllib.loads((directory / "task.toml").read_text())
        original = json.loads((Path(task["original_trial"]) / "result.json").read_text())
        original_image = json.loads(
            (Path(task["original_trial"]).parents[2] / "image/manifest.json").read_text()
        )
        if original_image.get("image_id") != task["image_id"]:
            raise ValueError("Plan image differs from the observed original environment")
        if not original.get("finished_at"):
            raise RuntimeError("Original trial not terminal")
        scope = output / name
        scope.mkdir()
        (scope / "logs/verifier").mkdir(parents=True)
        container = f"tb-verifier-envfix-{output.name[-12:].lower()}-{ordinal}"
        budget = float(config["verifier"]["timeout_sec"])
        record: dict[str, Any] = {
            "task": name,
            "original_trial": task["original_trial"],
            "original_reward": cast(dict[str, Any], original.get("verifier_result") or {}).get(
                "rewards"
            ),
            "original_exception": cast(dict[str, Any], original.get("exception_info") or {}).get(
                "exception_type"
            ),
            "status": "preparing",
            "container": container,
            "official_verifier_budget_seconds_including_repair": budget,
            "artifacts": task["artifacts"],
            "test_script_sha256": digest(directory / "tests/test.sh"),
        }
        manifest["results"].append(record)
        manifest["status"] = "running"
        save()
        created = False
        start = time.monotonic()
        try:
            identity = json.loads(
                checked(
                    name + "-image-identity",
                    [DOCKER, "image", "inspect", task["image_id"], "--format", "{{json .}}"],
                )["stdout"]
            )
            if (
                identity["Id"] != task["image_id"]
                or identity["Architecture"] != "amd64"
                or identity["Os"] != "linux"
            ):
                raise ValueError("Original local image identity/platform mismatch")
            record["image_id"] = identity["Id"]
            checked(
                name + "-create",
                [
                    DOCKER,
                    "run",
                    "-d",
                    "--name",
                    container,
                    "--pull",
                    "never",
                    "--cpus",
                    str(config["environment"]["cpus"]),
                    "--memory",
                    str(config["environment"]["memory_mb"]) + "m",
                    "-e",
                    "TB_VERIFIER_ISOLATED=1",
                    "--mount",
                    f"type=bind,source={(directory / 'tests').as_posix()},target=/tests,readonly",
                    "--mount",
                    f"type=bind,source={(scope / 'logs').as_posix()},target=/logs",
                    "--entrypoint",
                    "sh",
                    task["image_id"],
                    "-c",
                    "sleep 14400",
                ],
            )
            created = True
            checked(
                name + "-copy-bootstrap",
                [DOCKER, "cp", str(bootstrap), container + ":/verifier_env.py"],
            )
            for artifact in task["artifacts"]:
                if artifact.get("mode", "0644") not in {"0644", "0755"}:
                    raise ValueError("Only observed regular-file modes are supported")
                checked(
                    name + "-restore",
                    [DOCKER, "cp", artifact["source"], container + ":" + artifact["target"]],
                )
                observed = checked(
                    name + "-restored-hash",
                    [DOCKER, "exec", container, "sha256sum", artifact["target"]],
                )["stdout"].split()[0]
                if observed != artifact["sha256"]:
                    raise ValueError("Restored artifact hash mismatch")
                checked(
                    name + "-restore-file-mode",
                    [
                        DOCKER,
                        "exec",
                        container,
                        "chmod",
                        artifact.get("mode", "0644"),
                        artifact["target"],
                    ],
                )
            remaining = budget - (time.monotonic() - start)
            checked(
                name + "-prepare-dependencies",
                [
                    DOCKER,
                    "exec",
                    container,
                    "python",
                    "/verifier_env.py",
                    "--test-script",
                    "/tests/test.sh",
                    "--output",
                    "/logs/environment",
                    "--budget",
                    str(min(600, max(1, remaining))),
                ],
                timeout=max(1, remaining),
            )
            record["dependency_preparation"] = "passed"
            record["status"] = "verifying"
            save()
            remaining = budget - (time.monotonic() - start)
            if remaining <= 0:
                raise TimeoutError("Official verifier budget used by environment preparation")
            result = journal.run(
                name + "-original-verifier",
                [DOCKER, "exec", "-w", "/app", container, "bash", "/tests/test.sh"],
                timeout=remaining,
            )
            (scope / "verifier.stdout.txt").write_text(result["stdout"], encoding="utf-8")
            (scope / "verifier.stderr.txt").write_text(result["stderr"], encoding="utf-8")
            reward_file = scope / "logs/verifier/reward.txt"
            record.update(
                pytest_evidence(
                    result["stdout"], reward_file.read_text() if reward_file.is_file() else None
                )
            )
            record.update(
                status="verifier_timeout" if result["timed_out"] else "verified",
                verifier_command_exit_code=result["exit_code"],
            )
            if digest(directory / "tests/test.sh") != record["test_script_sha256"]:
                raise ValueError("Official source script changed")
        except Exception as error:
            record.update(
                status="environment_error", error_type=type(error).__name__, error=str(error)
            )
        finally:
            record["total_seconds"] = time.monotonic() - start
            if created:
                journal.run(
                    name + "-stop-own-verifier",
                    [DOCKER, "stop", "--timeout", "10", container],
                    timeout=15,
                )
            record["finished_at"] = datetime.now(UTC).isoformat()
            save()
        if record["status"] in {"environment_error", "verifier_timeout"}:
            manifest["status"] = "stopped_environment_error"
            break
    else:
        manifest["status"] = "finished"
    manifest["finished_at"] = datetime.now(UTC).isoformat()
    save()
    print(json.dumps({"output": str(output), "status": manifest["status"], "model_calls": 0}))


if __name__ == "__main__":
    main()
