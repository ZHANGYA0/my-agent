"""Read-only Terminal-Bench evidence inventory; never infer ability from errors.

Raw evidence remains separate from reviewed causal judgments. This module does
not execute task commands, call models, modify rewards, or read oracle solutions.
"""

# Chinese report templates intentionally use Chinese punctuation.
# ruff: noqa: RUF001
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def safe_excerpt(value: str, limit: int = 2500) -> str:
    value = re.sub(r"(?i)\b(?:ark|sk)-[a-z0-9-]{16,}", "[REDACTED]", value)
    value = re.sub(r"(?i)(Bearer\s+)\S+", r"\1[REDACTED]", value)
    return value if len(value) <= limit else value[:limit] + "\n[报告摘录结束，完整内容见原始现场]"


def inspect_trial(trial: Path) -> dict[str, Any]:
    raw = read_json(trial / "result.json")
    agent = trial / "agent"
    native = agent / "native"
    final = read_json(native / "final.json")
    counts: Counter[str] = Counter()
    model_failures: list[dict[str, Any]] = []
    completed_attempts: list[dict[str, Any]] = []
    observed_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    completed_without_usage = 0
    sequences: list[int] = []
    warnings: list[str] = []
    events = native / "events.jsonl"
    if events.is_file():
        with events.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    warnings.append("事件文件有不完整行，可能仍在写入；不能判定记录完整")
                    continue
                counts[event["type"]] += 1
                sequences.append(event["sequence"])
                if event["type"] == "model.failed":
                    model_failures.append(event.get("payload", {}))
                elif event["type"] == "model.completed":
                    payload = event.get("payload", {})
                    metadata = payload.get("provider_metadata", {})
                    completed_attempts.extend(metadata.get("gateway_attempts", []))
                    if "usage" not in payload:
                        completed_without_usage += 1
                    for key in observed_usage:
                        observed_usage[key] += payload.get("usage", {}).get(key, 0)
    command_summary: dict[str, Any] = {"count": 0, "missing_results": 0}
    database = agent / "terminal-commands.db"
    if database.is_file():
        with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as db:
            db.execute("PRAGMA query_only=ON")
            rows = db.execute("SELECT rpc_id,result_json,error_type FROM commands").fetchall()
            command_summary = {"count": len(rows), "missing_results": 0, "errors": []}
            for number, result, error_type in rows:
                if result is None:
                    command_summary["missing_results"] += 1
                response: dict[str, Any] = json.loads(result) if result else {}
                if error_type or response.get("error_type"):
                    command_summary["errors"].append(
                        {
                            "rpc_id": number,
                            "error_type": error_type or response.get("error_type"),
                            "execution_status": response.get("execution_status"),
                        }
                    )
    api_summary: dict[str, Any] = {}
    capture = native / "api-exchanges/exchanges.sqlite3"
    if capture.is_file():
        with sqlite3.connect(capture.resolve().as_uri() + "?mode=ro", uri=True) as db:
            db.execute("PRAGMA query_only=ON")
            metadata = [json.loads(row[0]) for row in db.execute("SELECT metadata FROM exchanges")]
            api_summary = {
                "exchanges": len(metadata),
                "http_statuses": dict(Counter(str(row.get("status_code")) for row in metadata)),
                "states": dict(Counter(row.get("state") for row in metadata)),
                "incomplete": sum(row.get("response_complete") is not True for row in metadata),
                "capture_errors": sum(row.get("capture_error") is not None for row in metadata),
            }
    exception: dict[str, Any] = raw.get("exception_info") or {}
    verifier: dict[str, Any] = raw.get("verifier_result") or {}
    return {
        "path": str(trial),
        "reward": verifier.get("rewards"),
        "exception_type": exception.get("exception_type"),
        "exception_message": safe_excerpt(exception.get("exception_message", "")),
        "native_status": final.get("status"),
        "native_error": final.get("error"),
        "usage": final.get("usage"),
        "usage_from_completed_model_events": observed_usage,
        "completed_events_without_usage": completed_without_usage,
        "turns": final.get("turns"),
        "event_counts": dict(counts),
        "events_present": events.is_file(),
        "event_sequences_contiguous": bool(sequences)
        and sequences == list(range(1, len(sequences) + 1)),
        "model_failures": model_failures,
        "completed_model_attempts": completed_attempts,
        "commands": command_summary,
        "api_capture": api_summary,
        "warnings": warnings,
    }


def collect_run(run: Path) -> list[dict[str, Any]]:
    manifest = read_json(run / "manifest.json")
    rows: list[dict[str, Any]] = []
    for record in manifest.get("task_results", []):
        task = record["task"]
        jobs = run / "tasks" / task / "jobs/trial"
        trials = (
            [
                inspect_trial(path)
                for path in sorted(jobs.iterdir())
                if path.is_dir() and (path / "agent").is_dir()
            ]
            if jobs.is_dir()
            else []
        )
        rows.append(
            {
                "task": task,
                "run": str(run),
                "status": record["status"],
                "reward": record.get("reward"),
                "reward_source": record.get("reward_source"),
                "observer_error_type": record.get("observer_error_type"),
                "n_errors": record.get("n_errors"),
                "error": record.get("error"),
                "job_result": record.get("job_result"),
                "trials": trials,
            }
        )
    return rows


def cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def write_report(runs: list[Path], output: Path, reviews: dict[str, Any]) -> None:
    output.mkdir(parents=True, exist_ok=False)
    rows = [row for run in runs for row in collect_run(run)]
    manifests: list[dict[str, Any]] = [
        {
            "run": str(run),
            "status": read_json(run / "manifest.json").get("status"),
            "pending_tasks": read_json(run / "manifest.json").get("pending_tasks", []),
            "solver_source_snapshot": read_json(run / "manifest.json").get(
                "solver_source_snapshot"
            ),
            "solver_snapshot_manifest_sha256": read_json(run / "manifest.json").get(
                "solver_snapshot_manifest_sha256"
            ),
        }
        for run in runs
    ]
    data = {
        "generated_at": datetime.now(UTC).isoformat(),
        "runs": manifests,
        "attempt_records": rows,
        "reviewed_causes": reviews,
    }
    (output / "evidence.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "# Terminal-Bench 2.1 现场与失败分析",
        "",
        "本报告只读已有现场，不重跑命令、不调用模型、不修改官方判分。",
        "未结束的运行只显示进度，不当成全量结论；环境/运行异常不等同于做错题。",
        "同题多次尝试逐次保留，不能挑最好结果冒充一次正式基线。",
        "HTTP 200 不等于完整流：同时核对 capture state 和 response_complete。"
        "超时流若没返回 usage，Runtime 用量累计不等于完整计费量；不伪造未知 token 数。",
        "",
        "## 运行范围",
        "",
    ]
    for manifest in manifests:
        lines.append(
            f"- `{manifest['run']}`：{manifest['status']}，"
            f"未结束清单 {len(manifest['pending_tasks'])} 题（含当前执行中的题）。"
        )
    lines.extend(
        [
            "",
            "成绩按批次分别统计，不合并新旧版本，不挑多次尝试中的最好结果：",
            "",
            "| 批次 | 已有官方判分 | reward=1 | 其他判分 | 运行异常 | 异常且未判分 | 当前活跃 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for manifest in manifests:
        cohort = [row for row in rows if row["run"] == manifest["run"]]
        # Official artifact correctness and execution exceptions are independent.
        # Harbor can verify artifacts after AgentTimeoutError and assign reward=1.
        scored = [row for row in cohort if row["reward"] is not None]
        active = [row for row in cohort if row["status"] in {"running", "preparing_image"}]
        errors = [
            row for row in cohort if row["status"] not in {"scored", "running", "preparing_image"}
        ]
        unscored = [row for row in errors if row["reward"] is None]
        lines.append(
            f"| {Path(manifest['run']).name} | {len(scored)} | "
            f"{sum(row['reward'] == 1 for row in scored)} | "
            f"{sum(row['reward'] != 1 for row in scored)} | {len(errors)} | "
            f"{len(unscored)} | {len(active)} |"
        )
    lines.extend(
        [
            "",
            "## 逐题总表",
            "",
            "| 批次 | 题目 | 运行状态 | 官方 reward | 已核验分类 | 现象 / 直接原因 | 现场 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for index, row in enumerate(rows, 1):
        review = reviews.get(f"{Path(row['run']).name}/{row['task']}", {})
        category = review.get(
            "category",
            "通过（仅指判分）"
            if row["status"] == "scored" and row["reward"] == 1
            else "运行中"
            if row["status"] in {"running", "preparing_image"}
            else "待核验，不能仅凭错误名定因",
        )
        lines.append(
            f"| {cell(Path(row['run']).name)} | {cell(row['task'])} | "
            f"{cell(row['status'])} | {cell(row['reward'])} | "
            f"{cell(category)} | "
            f"{cell(review.get('phenomenon', row.get('error') or '见逐题现场'))} | "
            f"[详情](case-{index:03d}.md) |"
        )
        details = [
            f"# {row['task']}",
            "",
            f"运行状态：{row['status']}；官方 reward：{row['reward']}。",
            "",
            "## 现象、原因和后续",
            "",
        ]
        if row.get("reward_source") or row.get("observer_error_type"):
            details.extend(
                [
                    f"- 判分来源：{row.get('reward_source') or '原始 Harbor 结果'}",
                    f"- 观察者异常标记：{row.get('observer_error_type') or '无'}",
                    "- 上述来源/标记不代表已补写缺失的 Harbor trial result。",
                    "",
                ]
            )
        for label, key in [
            ("问题现象", "phenomenon"),
            ("问题原因", "cause"),
            ("分类", "category"),
            ("已验证的依据", "evidence"),
            ("处理方案 / 待验证路径", "next_steps"),
            ("处理结果", "result"),
        ]:
            details.append(
                f"- {label}：{review.get(key, '尚未人工核验；以下事实不自动等于因果结论。')}"
            )
        details.extend(
            [
                "",
                "## 原始现场",
                "",
                f"任务目录：`{row['run']}/tasks/{row['task']}/`",
                "",
                "`agent/review.md` 可读命令概览；`terminal-commands.db` 保存完整命令和输出；",
                "`native/events.jsonl` 保存逐轮事件；`native/api-exchanges/` 保存脱敏实际收发；",
                "`verifier/` 和 `result.json` 保存独立判分与异常。准备阶段失败可能尚无这些文件。",
                "",
            ]
        )
        for trial in row["trials"]:
            details.extend(
                [
                    f"### Trial：`{Path(trial['path']).name}`",
                    "",
                    "以下是记录事实，不是自动诊断。",
                    "",
                    "```json",
                    safe_excerpt(json.dumps(trial, ensure_ascii=False, indent=2), 16000),
                    "```",
                    "",
                ]
            )
        (output / f"case-{index:03d}.md").write_text("\n".join(details), encoding="utf-8")
    lines.extend(
        [
            "",
            "## 分类口径",
            "",
            "- 环境问题：镜像/容器/联网/依赖下载/Provider 配额等外部条件；"
            "须有对应日志，不由 reward=0 猜测。",
            "- Agent 设计或接入问题：工具协议、上下文、预算、进程桥或错误恢复"
            "导致任务无法正常求解。",
            "- 模型求解问题：必要证据正常可读、工具正常执行，但算法、推理或实现"
            "未满足要求；须核对具体失败检查。",
            "- 验证器/题目问题：需独立依据与复核，不能因 Agent 失败就标争议。",
            "- 证据不足：明确缺什么、如何补证，不强行归因。",
            "",
        ]
    )
    (output / "README.md").write_text("\n".join(lines), encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(output),
                "attempt_records": len(rows),
                "run_statuses": [row["status"] for row in manifests],
            },
            ensure_ascii=True,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="append", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reviews", type=Path)
    args = parser.parse_args()
    reviews = read_json(args.reviews) if args.reviews else {}
    write_report([run.resolve() for run in args.run], args.output.resolve(), reviews)


if __name__ == "__main__":
    main()
