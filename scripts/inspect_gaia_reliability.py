"""Read-only inspection of a local GAIA run's reliability evidence.

The command prints status and error metadata, never prompts or answer keys.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any, cast

from my_agent.domain.events import AgentEvent
from my_agent.runtime.reducer import reduce_run


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _events(path: Path) -> list[AgentEvent]:
    with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as database:
        database.row_factory = sqlite3.Row
        rows = database.execute("SELECT * FROM agent_events ORDER BY sequence").fetchall()
    return [
        AgentEvent.model_validate(
            {
                **dict(row),
                "payload": json.loads(row["payload"]),
            }
        )
        for row in rows
    ]


def inspect(run_directory: Path, task_id: str | None) -> dict[str, Any]:
    manifest = run_directory / "manifest.json"
    results = run_directory / "results.json"
    cases = json.loads(results.read_text(encoding="utf-8"))["cases"]
    report: dict[str, Any] = {
        "manifest_sha256": _digest(manifest),
        "results_sha256": _digest(results),
        "selected": len(json.loads(manifest.read_text(encoding="utf-8"))["selected_task_ids"]),
        "recorded": len(cases),
        "statuses": dict(Counter(case["status"] for case in cases)),
        "correct": sum(case["correct"] is True for case in cases),
    }
    failure_reasons: Counter[str] = Counter()
    compaction_failures = 0
    for case in cases:
        if case["status"] != "failed":
            continue
        database_path = run_directory / "cases" / case["task_id"] / "events.db"
        with sqlite3.connect(f"file:{database_path.as_posix()}?mode=ro", uri=True) as database:
            last = database.execute(
                "SELECT type, payload FROM agent_events ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            compaction_failures += database.execute(
                "SELECT COUNT(*) FROM agent_events WHERE type = ?",
                ("context.compaction_failed",),
            ).fetchone()[0]
        if last is None:
            failure_reasons["missing_terminal_event"] += 1
            continue
        event_type, raw_payload = last
        payload = cast(dict[str, Any], json.loads(raw_payload))
        if event_type == "run.budget_exhausted":
            reason = f"budget:{payload.get('dimension', 'unknown')}"
        elif event_type == "run.failed":
            error = str(payload.get("error", ""))
            if "Model response incomplete: max_output_tokens" in error:
                reason = "model_incomplete:max_output_tokens"
            elif "Didn't receive a `response.completed` event" in error:
                reason = "stream_missing_completed"
            else:
                reason = f"run_failed:{error.split(':', 1)[0]}"
        else:
            reason = f"unexpected_terminal:{event_type}"
        failure_reasons[reason] += 1
    report["failure_reasons"] = dict(failure_reasons)
    report["compaction_failure_events_in_failed_cases"] = compaction_failures
    if task_id is None:
        return report
    if task_id not in {case["task_id"] for case in cases}:
        raise ValueError("Task ID is not present in results.json")
    database_path = run_directory / "cases" / task_id / "events.db"
    events = _events(database_path)
    failures: list[dict[str, Any]] = []
    for event in events:
        if event.type.value not in {
            "context.compaction_failed",
            "model.failed",
            "run.failed",
            "run.budget_exhausted",
        }:
            continue
        detail: dict[str, Any] = {
            "sequence": event.sequence,
            "type": event.type.value,
            "error": event.payload.get("error"),
            "dimension": event.payload.get("dimension"),
        }
        source = event.payload.get("source")
        if event.type.value == "context.compaction_failed" and isinstance(source, dict):
            typed_source = cast(dict[str, Any], source)
            detail["source"] = typed_source
            start = typed_source.get("item_start")
            end = typed_source.get("item_end_exclusive")
            if isinstance(start, int) and isinstance(end, int):
                state = reduce_run([prior for prior in events if prior.sequence < event.sequence])
                detail["source_tool_items"] = [
                    {"index": index, "kind": item.kind, "call_id": item.call_id}
                    for index, item in enumerate(state.items[start:end], start)
                    if item.kind in {"tool_call", "tool_result"}
                ]
        failures.append(detail)
    report["task"] = {
        "task_id": task_id,
        "events_db_sha256": _digest(database_path),
        "failures": failures,
    }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("--task-id")
    args = parser.parse_args()
    print(json.dumps(inspect(args.run_directory, args.task_id), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
