"""Build a local human-readable GAIA review from frozen runs and reviewed notes.

Offline only: dataset answers are never sent to an Agent. Never overwrites a report.
"""

# Human review text intentionally uses Chinese punctuation.
# ruff: noqa: RUF001

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from my_agent.evals.gaia import load_gaia_cases


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def literal(value: object) -> str:
    text = str(value)
    fence = "~" * max(4, 1 + max((len(part) for part in re.findall(r"~+", text)), default=0))
    return f"{fence}text\n{text}\n{fence}"


def build(args: argparse.Namespace) -> dict[str, Any]:
    root = args.dataset_root.resolve()
    output = args.output_directory.resolve()
    if not output.is_relative_to(root.parent) or output.is_relative_to(root):
        raise ValueError("Report must remain local to benchmark workspace, outside dataset.")
    notes = json.loads(args.notes.read_text(encoding="utf-8"))
    cases = {
        c.task_id: c
        for c in load_gaia_cases(args.metadata, root, require_attachments=False)
    }
    attempts: dict[str, list[tuple[dict[str, Any], Path]]] = {}
    reviewed = {item["task_id"]: item for item in notes["cases"]}
    sources = {
        str(args.metadata.resolve()): digest(args.metadata),
        str(args.notes.resolve()): digest(args.notes),
    }
    manifests: list[dict[str, Any]] = []
    for directory in args.run_directory:
        directory = directory.resolve()
        for name in ("manifest.json", "results.json", "predictions.jsonl"):
            source = directory / name
            sources[str(source)] = digest(source)
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        manifests.append(manifest)
        batch = json.loads((directory / "results.json").read_text(encoding="utf-8"))
        prediction_text = (directory / "predictions.jsonl").read_text(encoding="utf-8")
        prediction_lines = prediction_text.splitlines()
        predictions = {
            row["task_id"]: row["model_answer"]
            for row in (
                json.loads(line)
                for line in prediction_lines
                if line.strip()
            )
        }
        for row in batch["cases"]:
            task_id = row["task_id"]
            attempts.setdefault(task_id, []).append(
                ({**row, "model_answer": predictions[task_id]}, directory),
            )
    if len(reviewed) != len(notes["cases"]) or reviewed.keys() != attempts.keys():
        raise ValueError("Reviewed notes must match executed tasks exactly, without duplicates.")
    rows: dict[str, tuple[dict[str, Any], Path]] = {}
    for task_id, choices in attempts.items():
        selected = reviewed[task_id].get("canonical_run")
        if selected is not None:
            choices = [choice for choice in choices if choice[1] == Path(selected).resolve()]
        if len(choices) != 1:
            raise ValueError("One explicitly selected canonical execution per task is required.")
        rows[task_id] = choices[0]
    if not reviewed.keys() <= cases.keys():
        raise ValueError("Unknown dataset task.")
    for task_id in reviewed:
        attachment = cases[task_id].attachment
        if attachment is not None:
            if not attachment.is_file():
                raise ValueError("A reviewed task attachment is missing.")
            sources[str(attachment)] = digest(attachment)
    for item in reviewed.values():
        if any(
            not isinstance(item.get(k), str) or not item[k].strip()
            for k in (
                "title",
                "question_zh",
                "phenomenon",
                "cause",
                "attempts",
                "result",
                "next",
                "confidence",
                "short_cause",
                "short_result",
            )
        ):
            raise ValueError("Each review needs question, cause, attempts, result and next step.")
    output.mkdir(parents=True, exist_ok=False)
    correct = sum(bool(row["correct"]) for row, _ in rows.values())
    statuses = dict(Counter(row["status"] for row, _ in rows.values()))
    summary = [
        "# GAIA 剩余题目复测与人工复核",
        "",
        notes["opening"],
        "",
        f"本轮实际执行 **{len(rows)} 题，原始严格匹配 {correct} 题**。"
        "这只是旧失败项的定向复测，不是新的全量正确率；未改原题、标准答案或评分。",
        "",
        "## 先看结论",
        "",
        *notes["findings"],
        "",
        "## 逐题速览",
        "",
        "点击题目可看完整原题、实际答复、原因、处理过程和核验入口。",
        "",
        "| 题目 | 本轮严格分 | 实际答案 / 标准答案（长答截短） | "
        "出错位置或待核问题 | 当前处理结果 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for task_id, item in reviewed.items():
        case = cases[task_id]
        row, directory = rows[task_id]
        db = directory / "cases" / task_id / "events.db"
        sources[str(db)] = digest(db)
        with sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True) as conn:
            finals = conn.execute(
                "SELECT sequence,payload FROM agent_events WHERE type='run.completed' "
                "ORDER BY sequence DESC"
            ).fetchall()
        final = json.loads(finals[0][1]).get("output") if finals else None
        target = output / f"{task_id}.md"
        state = "通过" if row["correct"] else "未通过"
        attachment = (
            f"[{case.attachment.name}]({case.attachment.as_posix()})"
            if case.attachment
            else "无附件。"
        )
        actual_cell = str(row.get("model_answer") or "未提取到答案").replace("|", "\\|")
        actual_cell = actual_cell.replace("\n", "<br>")
        gold_cell = case.answer.replace("|", "\\|").replace("\n", "<br>")
        scene = args.scenes_directory.resolve() / (task_id + ".md")
        content = [
            f"# L{case.level} {item['title']}",
            "",
            item["question_zh"],
            "",
            f"**本轮结果：{state}；运行状态：{row['status']}。**",
            "",
            "| 实际最终答案 | 原始标准答案 |",
            "| --- | --- |",
            f"| {actual_cell} | {gold_cell} |",
            "",
            "## 问题现象",
            "",
            item["phenomenon"],
            "",
            "## 原因与证据",
            "",
            item["cause"],
            "",
            f"归因把握：{item['confidence']}。",
            "",
            "## 尝试的解决路径",
            "",
            item["attempts"],
            "",
            "## 结果与下一步",
            "",
            item["result"],
            "",
            item["next"],
            "",
            "## 完整题面与现场",
            "",
            "<details><summary>完整原始题面</summary>",
            "",
            literal(case.question),
            "",
            "</details>",
            "",
            "原始附件：",
            "",
            attachment,
            "",
            "<details><summary>本轮实际完整答复</summary>",
            "",
            literal(final) if final is not None else "未成功交付最终答复。",
            "",
            "</details>",
            "",
            f"[本轮公开工具现场]({scene.as_posix()}) · "
            f"[原始事件库]({db.as_posix()}) · "
            f"[运行配置]({(directory / 'manifest.json').as_posix()})",
            "",
            f"模型：{row.get('model')}；耗时：{round(row.get('duration_ms', 0) / 1000, 2)} 秒；"
            f"task_id：`{task_id}`。",
            "",
            f"[返回总览]({(output / 'index.md').as_posix()})",
            "",
        ]
        target.write_text("\n".join(content), encoding="utf-8")
        summary.append(
            f"| [L{case.level} {item['title']}]({target.as_posix()}) | {state} "
            f"| {actual_cell[:90]} / {gold_cell[:90]} "
            f"| {item['short_cause']} | {item['short_result']} |"
        )
    summary += [
        "",
        "## 核验边界",
        "",
        notes["boundaries"],
        "",
        f"运行状态统计：`{json.dumps(statuses, ensure_ascii=False)}`。",
        "",
        "完整工具现场保留所有尝试；摘要只引用公开答复和工具证据，不展示私有推理。"
        "题面、标准答案和附件仅供本地授权复核，不公开上传。",
        "",
    ]
    (output / "index.md").write_text("\n".join(summary), encoding="utf-8")
    for path, expected in sources.items():
        if digest(Path(path)) != expected:
            raise RuntimeError("Source changed while building report; retain output for diagnosis.")
    result: dict[str, Any] = {
        "cases": len(rows),
        "strict_correct": correct,
        "models_called": 0,
        "code_snapshots": sorted({m["code_snapshot_sha256"] for m in manifests}),
        "sources_sha256": sources,
        "builder_sha256": digest(Path(__file__)),
        "outputs_sha256": {p.name: digest(p) for p in output.glob("*.md")},
    }
    (output / "manifest.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {k: result[k] for k in ("cases", "strict_correct", "models_called")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--notes", type=Path, required=True)
    parser.add_argument("--run-directory", type=Path, action="append", required=True)
    parser.add_argument("--scenes-directory", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    print(json.dumps(build(parser.parse_args())))


if __name__ == "__main__":
    main()
