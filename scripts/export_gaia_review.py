"""Export local, read-only GAIA review scenes; never send gold answers to a model.

The output contains gated dataset text and must remain in the local workspace.
Public answer text and tool evidence are included; private reasoning is omitted.
"""

# Chinese review documents intentionally retain Chinese punctuation.
# ruff: noqa: RUF001

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, cast

from my_agent.evals.gaia import load_gaia_cases


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _literal(value: object, limit: int = 2000) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    clipped = text[:limit]
    fence = "~" * max(4, 1 + max((len(m) for m in re.findall(r"~+", clipped)), default=0))
    suffix = "\n[展示截断；完整内容见原事件库]" if len(text) > limit else ""
    return f"{fence}text\n{clipped}{suffix}\n{fence}"


def public_tool_scene(data: dict[str, Any]) -> dict[str, Any]:
    """Keep actionable denial feedback as well as execution outcomes, never private fields."""
    return {
        key: data[key]
        for key in (
            "call",
            "output",
            "error_type",
            "error_summary",
            "reason",
            "source",
        )
        if key in data
    }


def export(args: argparse.Namespace) -> dict[str, object]:
    handoff: Path = args.handoff.resolve()
    metadata: Path = args.metadata.resolve()
    root: Path = args.dataset_root.resolve()
    output: Path = args.output_directory.resolve()
    if not output.is_relative_to(root.parent) or output.is_relative_to(root):
        raise ValueError("Review output must stay in the benchmark workspace, outside dataset.")
    identifiers = set(
        re.findall(
            r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b",
            handoff.read_text(encoding="utf-8"),
        )
    )
    cases = {
        case.task_id: case
        for case in load_gaia_cases(
            metadata,
            root,
            require_attachments=False,
        )
    }
    if not identifiers or identifiers - cases.keys():
        raise ValueError("Review IDs must all exist in the original validation metadata.")
    snapshots: dict[str, str] = {str(metadata): _sha(metadata), str(handoff): _sha(handoff)}
    batches: list[tuple[Path, list[dict[str, Any]]]] = []
    for raw in args.run_directory:
        batch = raw.resolve()
        results = batch / "results.json"
        manifest = batch / "manifest.json"
        snapshots[str(results)] = _sha(results)
        snapshots[str(manifest)] = _sha(manifest)
        rows = cast(dict[str, Any], json.loads(results.read_text(encoding="utf-8")))
        batches.append((batch, rows["cases"]))
    output.mkdir(parents=True, exist_ok=False)
    index = [
        "# GAIA 本地人工复核现场",
        "",
        "仅供已获数据集访问权限的用户本地复核；不要公开上传。",
        "标准答案仅在此离线导出阶段读取，未注入任何 Agent 请求。",
        "不同批次逐一展示，不拼分、不挑选最好的一次；未导出的其他尝试见主交接文档。",
        f"[问题归因与待确认项]({handoff.as_posix()})",
        "",
    ]
    for task_id in sorted(identifiers):
        case = cases[task_id]
        if case.attachment is not None and case.attachment.is_file():
            snapshots[str(case.attachment)] = _sha(case.attachment)
        lines = [
            f"# L{case.level} · {task_id}",
            "",
            "## 原始题面",
            "",
            _literal(case.question, 20000),
            "",
            "## 原始标准答案（仅供离线复核）",
            "",
            _literal(case.answer),
            "",
            "## 原始附件",
            "",
            f"[{case.attachment.name}]({case.attachment.as_posix()})"
            if case.attachment
            else "无附件。",
            "",
            "## 保存的执行现场",
            "",
        ]
        matched_run = False
        for batch, rows in batches:
            row = next((item for item in rows if item["task_id"] == task_id), None)
            if row is None:
                continue
            matched_run = True
            db = batch / "cases" / task_id / "events.db"
            snapshots[str(db)] = _sha(db)
            with sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True) as connection:
                events = connection.execute(
                    "SELECT sequence,type,payload FROM agent_events "
                    "WHERE type IN ('model.completed','run.completed','run.failed',"
                    "'run.budget_exhausted','tool.started','tool.completed','tool.failed',"
                    "'tool.denied') ORDER BY sequence"
                ).fetchall()
            final_output = next(
                (
                    json.loads(payload).get("output")
                    for _, kind, payload in reversed(events)
                    if kind == "run.completed"
                ),
                None,
            )
            score = (
                ("通过" if row.get("correct") else "未通过")
                if row.get("status") == "completed" and final_output is not None
                else "未形成可评分的最终交付；原始统计见下方，不计作普通答错"
            )
            lines += [
                f"### {batch.name}",
                "",
                f"- 模型: {row.get('model', '未记录')}",
                f"- 执行状态: {row.get('status', '未记录')}",
                f"- 原始严格评分: {score}",
                "",
                "实际最终答复:",
                "",
                _literal(final_output) if final_output is not None else "没有成功交付的最终答复。",
                "",
                f"[原事件库]({db.as_posix()}) · [执行配置]({(batch / 'manifest.json').as_posix()})",
                "",
                "<details><summary>公开答复与工具现场（不包含私有推理）</summary>",
                "",
                "原始运行统计:",
                "",
                _literal(row, 10000),
                "",
            ]
            for sequence, kind, payload in events:
                data: dict[str, Any] = json.loads(payload)
                if kind == "model.completed":
                    if not data.get("final_text"):
                        continue
                    content: object = data["final_text"]
                elif kind.startswith("tool."):
                    content = public_tool_scene(data)
                else:
                    content = data
                lines += [f"事件 {sequence} · {kind}", "", _literal(content), ""]
            lines += ["</details>", ""]
        if not matched_run:
            lines += ["所选批次没有本题执行记录；此处仅展示题面，不代表已经运行。", ""]
        target = output / f"{task_id}.md"
        target.write_text("\n".join(lines), encoding="utf-8")
        label = case.question.replace("\n", " ")[:80].replace("[", "\\[").replace("]", "\\]")
        index.append(f"- [L{case.level} · {task_id[:8]} · {label}]({target.as_posix()})")
    for filename, digest in snapshots.items():
        if _sha(Path(filename)) != digest:
            raise RuntimeError("A source changed during export; retain output for diagnosis.")
    (output / "index.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    result: dict[str, object] = {
        "cases": len(identifiers),
        "models_called": 0,
        "raw_sources_unchanged": True,
        "exporter_sha256": _sha(Path(__file__).resolve()),
        "sources_sha256": snapshots,
        "outputs_sha256": {p.name: _sha(p) for p in output.glob("*.md")},
    }
    (output / "manifest.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {key: result[key] for key in ("cases", "models_called", "raw_sources_unchanged")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--handoff", type=Path, required=True)
    parser.add_argument("--run-directory", type=Path, action="append", required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    print(json.dumps(export(parser.parse_args())))


if __name__ == "__main__":
    main()
