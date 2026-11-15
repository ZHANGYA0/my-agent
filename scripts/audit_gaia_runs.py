"""Read-only, answer-free audit of every case in a local GAIA run.

Prints event-backed operational metadata. It never loads questions or answer keys.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any, cast


def audit(run_directory: Path) -> list[dict[str, Any]]:
    cases = cast(
        list[dict[str, Any]],
        json.loads((run_directory / "results.json").read_text(encoding="utf-8"))["cases"],
    )
    report: list[dict[str, Any]] = []
    for case in cases:
        task_id = case["task_id"]
        database_path = run_directory / "cases" / task_id / "events.db"
        with sqlite3.connect(f"file:{database_path.as_posix()}?mode=ro", uri=True) as database:
            rows = database.execute(
                "SELECT sequence, type, payload FROM agent_events ORDER BY sequence"
            ).fetchall()
        events: list[tuple[int, str, dict[str, Any]]] = [
            (int(sequence), str(kind), cast(dict[str, Any], json.loads(str(raw))))
            for sequence, kind, raw in rows
        ]
        calls: Counter[str] = Counter()
        tool_errors: Counter[str] = Counter()
        tool_error_types: Counter[str] = Counter()
        repeated: Counter[str] = Counter()
        large_results = 0
        approvals: Counter[str] = Counter()
        http_statuses: Counter[str] = Counter()
        captured_bytes = 0
        for _, kind, payload in events:
            call_raw = payload.get("call")
            call = cast(dict[str, Any], call_raw) if isinstance(call_raw, dict) else {}
            name = call.get("name")
            if kind == "tool.proposed" and name:
                calls[name] += 1
                repeated[json.dumps([name, call.get("arguments")], sort_keys=True)] += 1
            elif kind == "tool.failed" and name:
                tool_errors[name] += 1
                tool_error_types[str(payload.get("error_type", "unknown"))] += 1
            elif kind == "tool.completed":
                try:
                    output = json.loads(payload.get("output", ""))
                except (TypeError, json.JSONDecodeError):
                    output = {}
                output_data = cast(dict[str, Any], output) if isinstance(output, dict) else {}
                if output_data.get("truncated"):
                    large_results += 1
                    captured_bytes += int(output_data.get("total_bytes", 0))
                if name in {"web_fetch", "browser_render"}:
                    status = output_data.get("status_code")
                    if status is None and output_data.get("truncated"):
                        preview = output_data.get("preview", "")
                        try:
                            parsed_preview = json.loads(str(preview))
                            if isinstance(parsed_preview, dict):
                                status = cast(dict[str, Any], parsed_preview).get("status_code")
                        except (TypeError, ValueError, AttributeError):
                            pass
                    if status is not None:
                        http_statuses[str(status)] += 1
            elif kind == "tool.approval_required" and name:
                approvals[name] += 1
        terminal: tuple[int, str, dict[str, Any]] = events[-1] if events else (0, "missing", {})
        final_model = next(
            (event for event in reversed(events) if event[1] == "model.completed"), None
        )
        final_approval = next(
            (event for event in reversed(events) if event[1] == "tool.approval_required"), None
        )
        pending_call = (
            cast(dict[str, Any], final_approval[2].get("call"))
            if final_approval is not None and isinstance(final_approval[2].get("call"), dict)
            else {}
        )
        report.append(
            {
                "task_id": task_id,
                "status": case["status"],
                "correct": case["correct"],
                "format_ok": bool(case.get("format_ok", False)),
                "turns": sum(kind == "turn.started" for _, kind, _ in events),
                "model_calls": sum(kind == "model.started" for _, kind, _ in events),
                "tool_calls": sum(calls.values()),
                "tools": dict(calls),
                "tool_failures": dict(tool_errors),
                "tool_error_types": dict(tool_error_types),
                "large_tool_results": large_results,
                "large_result_bytes": captured_bytes,
                "repeat_exact_calls": sum(count - 1 for count in repeated.values() if count > 1),
                "approvals": dict(approvals),
                "http_statuses": dict(http_statuses),
                "terminal_sequence": terminal[0],
                "terminal_type": terminal[1],
                "terminal_dimension": terminal[2].get("dimension"),
                "terminal_error_type": str(terminal[2].get("error", "")).split(":", 1)[0],
                "final_model_sequence": final_model[0] if final_model is not None else None,
                "final_model_tool_calls": (
                    [
                        str(call.get("name", ""))
                        for call in cast(list[dict[str, Any]], final_model[2].get("tool_calls", []))
                    ]
                    if final_model is not None
                    else []
                ),
                "last_approval_sequence": final_approval[0] if final_approval else None,
                "pending_tool": pending_call.get("name") if case["status"] == "paused" else None,
            }
        )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.run_directory), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
