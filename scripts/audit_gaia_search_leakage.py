"""Conservatively flag public-answer leakage in a GAIA run's web traces.

This is an audit heuristic, not a substitute for reading the event history.
It does not load answer keys or change benchmark scores.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, cast

WEB_TOOLS = {
    "web_search",
    "web_archive_search",
    "web_fetch",
    "exa_contents",
    "browser_render",
    "tool_result_read",
    "tool_result_search",
}
SOURCE_MARKERS = (
    re.compile(r"gaia-benchmark", re.IGNORECASE),
    re.compile(r"[/\\]gaia[/\\]gaia\.(?:txt|jsonl?|parquet)", re.IGNORECASE),
    re.compile(r"\btrue_answer\b|\bground_truth\b", re.IGNORECASE),
    re.compile(r"huggingface\.co/datasets/[^\s\"']*gaia", re.IGNORECASE),
    re.compile(r"\berror\s+case\s+level\s*[123]\s*#\s*\d+\s+question\s*:", re.IGNORECASE),
)


def audit(run_directory: Path) -> list[dict[str, object]]:
    results = cast(
        dict[str, Any],
        json.loads((run_directory / "results.json").read_text(encoding="utf-8")),
    )
    output: list[dict[str, object]] = []
    for case in cast(list[dict[str, Any]], results["cases"]):
        task_id = str(case["task_id"])
        database_path = run_directory / "cases" / task_id / "events.db"
        with sqlite3.connect(f"file:{database_path.as_posix()}?mode=ro", uri=True) as database:
            rows = database.execute(
                "SELECT sequence,type,payload FROM agent_events "
                "WHERE type IN ('tool.proposed','tool.completed') ORDER BY sequence"
            ).fetchall()
        findings: list[dict[str, object]] = []
        for sequence, kind, raw in rows:
            payload = cast(dict[str, Any], json.loads(str(raw)))
            call_raw: object = payload.get("call")
            if not isinstance(call_raw, dict):
                continue
            call = cast(dict[str, object], call_raw)
            if call.get("name") not in WEB_TOOLS:
                continue
            if kind == "tool.proposed":
                arguments_raw: object = call.get("arguments")
                if not isinstance(arguments_raw, dict):
                    continue
                arguments = cast(dict[str, object], arguments_raw)
                query = arguments.get("query")
                if isinstance(query, str) and (
                    task_id.casefold() in query.casefold()
                    or re.search(r"\bGAIA\b|answer\s*key|evaluation\s*log", query, re.I)
                ):
                    findings.append(
                        {
                            "sequence": sequence,
                            "reason": "query_mentions_benchmark",
                            "excerpt": query[:200],
                        }
                    )
            else:
                content = str(payload.get("output", ""))
                for marker in SOURCE_MARKERS:
                    match = marker.search(content)
                    if match:
                        start = max(0, match.start() - 50)
                        findings.append(
                            {
                                "sequence": sequence,
                                "reason": "answer_source_marker",
                                "excerpt": content[start : match.end() + 120],
                            }
                        )
                        break
        output.append(
            {
                "task_id": task_id,
                "correct": case.get("correct"),
                "flagged": bool(findings),
                "findings": findings,
            }
        )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    args = parser.parse_args()
    # Keep audit output readable through legacy Windows console encodings.
    print(json.dumps(audit(args.run_directory), ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
