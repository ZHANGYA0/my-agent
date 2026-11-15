"""Replay a saved GAIA terminal request without changing or exposing its answer.

This is a diagnostic model call. Stdout contains only response shape and timing.
An explicitly requested local report also retains the generated answer for audit.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from time import perf_counter
from typing import Any, Literal, cast
from uuid import uuid4

from my_agent.domain.models import ModelInputItem, ModelRequest, RunState
from my_agent.evals.gaia import gaia_answer_matches, load_gaia_cases
from my_agent.models.providers.volcengine import VolcengineResponsesProvider
from my_agent.runtime.loop import _terminal_task_reminder  # pyright: ignore[reportPrivateUsage]

_TOOL_MARKUP = re.compile(r"<[^>\n]*DSML[^>\n]*tool_calls>", re.IGNORECASE)


def _last_request(path: Path) -> tuple[int, dict[str, Any]]:
    with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as database:
        rows = database.execute(
            "SELECT sequence, payload FROM agent_events WHERE type = 'model.started' "
            "ORDER BY sequence DESC LIMIT 1"
        ).fetchall()
    if not rows:
        raise ValueError("Case has no model.started event")
    sequence, raw = rows[0]
    return int(sequence), cast(dict[str, Any], json.loads(str(raw)))


async def replay(
    directory: Path,
    task_id: str,
    *,
    json_final: bool = False,
    final_user: bool = False,
    repeat_task: bool = False,
    max_output_tokens: int | None = None,
    timeout_seconds: float = 120,
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None,
    grade_metadata: Path | None = None,
) -> dict[str, Any]:
    path = directory / "cases" / task_id / "events.db"
    sequence, payload = _last_request(path)
    snapshot = cast(dict[str, Any], payload["request"])
    api_key = os.environ.get("MY_AGENT_VOLCENGINE_API_KEY")
    if not api_key:
        raise ValueError("MY_AGENT_VOLCENGINE_API_KEY is not configured")
    provider = VolcengineResponsesProvider(api_key)
    items = [ModelInputItem.model_validate(item) for item in snapshot["items"]]
    if final_user or repeat_task:
        reminder = (
            "\n\n" + _terminal_task_reminder(RunState(run_id=uuid4(), items=items))
            if repeat_task
            else ""
        )
        items.append(
            ModelInputItem.message(
                "user",
                "Stop researching. Do not call tools. Based only on evidence already in this "
                "conversation, answer my original question now. Return one JSON object with "
                "exactly the string field final_answer. That string must preserve the exact "
                "user-facing output format requested earlier, including any required literal "
                "answer prefix. If evidence is insufficient, say so in that field rather than "
                "inventing a fact." + reminder,
            )
        )
    request = ModelRequest(
        model=str(payload["model"]),
        instructions=(
            str(snapshot["instructions"])
            + (
                "\n\nReturn exactly one JSON object with a string field final_answer "
                "containing the user-facing answer. Do not emit tool calls or markup."
                if json_final
                else ""
            )
        ),
        items=items,
        tools=[],
        tool_choice="none",
        output_format="json_object" if json_final else "text",
        max_output_tokens=max_output_tokens or cast(int | None, payload.get("max_output_tokens")),
        reasoning_effort=reasoning_effort,
    )
    started = perf_counter()
    try:
        async with asyncio.timeout(timeout_seconds):
            result = await provider.generate(request)
    except (TimeoutError, RuntimeError) as error:
        return {
            "task_id": task_id,
            "status": "failed",
            "error_type": type(error).__name__,
            "source_model_started_sequence": sequence,
            "source_events_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "request_reasoning_effort": reasoning_effort,
            "repeat_task": repeat_task,
            "max_output_tokens": request.max_output_tokens,
            "timeout_seconds": timeout_seconds,
            "duration_ms": round((perf_counter() - started) * 1_000, 2),
            "generated_text": "",
        }
    answer = result.final_text or ""
    parsed: object = None
    if json_final:
        try:
            parsed = json.loads(answer)
        except json.JSONDecodeError:
            pass
    parsed_object = cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}
    parsed_answer: object = parsed_object.get("final_answer")
    report = {
        "task_id": task_id,
        "status": "completed",
        "source_model_started_sequence": sequence,
        "source_events_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "request_tool_choice": provider._request_arguments(request).get("tool_choice"),  # pyright: ignore[reportPrivateUsage]
        "request_output_format": request.output_format,
        "request_reasoning_effort": request.reasoning_effort,
        "max_output_tokens": request.max_output_tokens,
        "final_user": final_user,
        "repeat_task": repeat_task,
        "response_has_text": bool(answer.strip()),
        "response_tool_calls": len(result.tool_calls),
        "response_has_dsml_markup": bool(_TOOL_MARKUP.search(answer)),
        "response_has_valid_final_answer_object": (isinstance(parsed_answer, str)),
        "parsed_final_has_answer_marker": (
            isinstance(parsed_answer, str) and "FINAL ANSWER:" in parsed_answer.upper()
        ),
        "response_json_keys": sorted(str(key) for key in parsed_object),
        "response_text_bytes": len(answer.encode("utf-8")),
        "output_tokens": result.usage.output_tokens,
        "generated_text": answer,
        "duration_ms": round((perf_counter() - started) * 1_000, 2),
    }
    if grade_metadata is not None:
        cases = load_gaia_cases(
            grade_metadata, grade_metadata.parents[2], require_attachments=False
        )
        case = next(case for case in cases if case.task_id == task_id)
        graded_answer = parsed_answer if isinstance(parsed_answer, str) else answer
        report["matches_local_validation_answer"] = gaia_answer_matches(graded_answer, case.answer)
        report["grade_metadata_sha256"] = hashlib.sha256(
            await asyncio.to_thread(grade_metadata.read_bytes)
        ).hexdigest()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--json-final", action="store_true")
    parser.add_argument("--final-user", action="store_true")
    parser.add_argument("--repeat-task", action="store_true")
    parser.add_argument("--output-report", type=Path)
    parser.add_argument("--max-output-tokens", type=int)
    parser.add_argument("--timeout-seconds", type=float, default=120)
    parser.add_argument("--reasoning-effort", choices=("none", "minimal", "low", "medium", "high"))
    parser.add_argument("--grade-metadata", type=Path)
    args = parser.parse_args()
    if args.output_report and args.output_report.exists():
        raise FileExistsError("Refusing to overwrite an existing diagnostic report.")
    if args.max_output_tokens is not None and not 1 <= args.max_output_tokens <= 65_536:
        raise ValueError("Diagnostic output cap must be between 1 and 65536.")
    if not 1 <= args.timeout_seconds <= 120:
        raise ValueError("Diagnostic timeout must be between 1 and 120 seconds.")
    report = asyncio.run(
        replay(
            args.run_directory,
            args.task_id,
            json_final=args.json_final,
            final_user=args.final_user,
            repeat_task=args.repeat_task,
            max_output_tokens=args.max_output_tokens,
            timeout_seconds=args.timeout_seconds,
            reasoning_effort=args.reasoning_effort,
            grade_metadata=args.grade_metadata,
        )
    )
    generated_text = report.pop("generated_text")
    if args.output_report:
        with args.output_report.open("x", encoding="utf-8") as destination:
            json.dump(
                {**report, "generated_text": generated_text},
                destination,
                ensure_ascii=False,
                indent=2,
            )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
