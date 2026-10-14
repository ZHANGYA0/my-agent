"""Paired post-run diagnosis using the same saved evidence; not a GAIA rerun.

No expected answers or parent audit findings enter a model request. Both variants
retain the same original history. Tools are disabled only for this attribution
probe; follow-up full Agent runs must independently retrieve missing evidence.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any, cast
from uuid import uuid4

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.domain.models import ModelInputItem, ModelRequest, RunState
from my_agent.evals.gaia import extract_final_answer, gaia_answer_matches, load_gaia_cases
from my_agent.runtime.loop import _terminal_task_reminder  # pyright: ignore[reportPrivateUsage]
from scripts.replay_volcengine_terminal import _last_request  # pyright: ignore[reportPrivateUsage]

CONTRACT = (
    "\n\nCompletion evidence review: reread the exact user request below and audit the "
    "proposed result against every selection condition and requested final quantity. "
    "A familiar formula is not proof that it is the specified source equation. "
    "A source value with a different physical dimension is not the requested result. "
    "A retrieved title or record without the required date, scope or relationship "
    "does not satisfy that constraint. Correct supported errors; if evidence is "
    "missing, report the specific gap rather than claim a verified answer. "
    "Include concise, externally checkable evidence_gaps in the JSON object. "
    "Do not include private deliberation.\n"
)
SCRIPT_PATH = Path(__file__).resolve()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def run(args: argparse.Namespace) -> None:
    root: Path = args.output_directory.resolve()
    await asyncio.to_thread(root.mkdir, parents=True, exist_ok=False)
    settings = Settings(provider="deepseek", model="deepseek-v4.1-flash")
    provider = build_provider(settings)
    plan: dict[str, Any] = {
        "created_at": datetime.now(UTC).isoformat(),
        "provider": settings.provider,
        "model": settings.resolved_model,
        "diagnostic_only": True,
        "tools_enabled": False,
        "max_output_tokens": 16384,
        "reasoning_effort": "low",
        "candidate_contract": CONTRACT,
        "text_completed_review": args.text_completed_review,
        "script_sha256": digest(SCRIPT_PATH),
        "cases": [],
    }
    requests: list[tuple[str, str, ModelRequest, Path]] = []
    for task_id in args.task_id:
        database = args.run_directory.resolve() / "cases" / task_id / "events.db"
        sequence, payload = _last_request(database)
        snapshot = payload["request"]
        items = [ModelInputItem.model_validate(item) for item in snapshot["items"]]
        if args.text_completed_review:
            with sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True) as connection:
                row = connection.execute(
                    "SELECT payload FROM agent_events WHERE type='run.completed' "
                    "ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
            if row is None:
                raise ValueError("Completed-answer review requires a completed source run")
            answer = json.loads(row[0]).get("output")
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError("Source run lacks a nonempty final answer")
            items.append(ModelInputItem.message("assistant", answer))
        reminder = _terminal_task_reminder(RunState(run_id=uuid4(), items=items))
        entry: dict[str, Any] = {
            "task_id": task_id,
            "database": str(database),
            "database_sha256": digest(database),
            "sequence": sequence,
        }
        variants: list[dict[str, str]] = []
        entry["variants"] = variants
        for variant in ("baseline", "candidate"):
            variant_items = list(items)
            instructions = str(snapshot["instructions"]) + (
                CONTRACT + reminder
                if variant == "candidate" and not args.text_completed_review
                else ""
            )
            if args.text_completed_review:
                variant_items.append(
                    ModelInputItem.message(
                        "system",
                        "Review the preceding proposed answer using only the supplied evidence. "
                        "No new tools are available in this attribution diagnostic. "
                        "Give a concise source-checkable assessment of supported or missing "
                        "evidence (not private deliberation), then FINAL ANSWER: and your "
                        "supported result or the specific missing evidence."
                        + (CONTRACT + reminder if variant == "candidate" else ""),
                    )
                )
            else:
                instructions += (
                    "\nReturn a JSON object with a string final_answer. "
                    "No tools are available in this diagnostic."
                )
            request = ModelRequest(
                model=settings.resolved_model,
                instructions=instructions,
                items=variant_items,
                tools=[],
                tool_choice="none",
                output_format="text" if args.text_completed_review else "json_object",
                max_output_tokens=16384,
                reasoning_effort="low",
            )
            request_json = request.model_dump_json()
            filename = f"{task_id}-{variant}-request.json"
            (root / filename).write_text(request_json, encoding="utf-8")
            variants.append(
                {
                    "name": variant,
                    "request_file": filename,
                    "sha256": hashlib.sha256(request_json.encode()).hexdigest(),
                }
            )
            requests.append((task_id, variant, request, database))
        plan["cases"].append(entry)
    (root / "plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    reports: list[dict[str, Any]] = []
    try:
        for task_id, variant, request, database in requests:
            started = perf_counter()
            report: dict[str, Any] = {"task_id": task_id, "variant": variant}
            try:
                async with asyncio.timeout(180):
                    response = await provider.generate(request)
                report.update(
                    status="completed",
                    generated_text=response.final_text,
                    usable_text=bool((response.final_text or "").strip()),
                    usage=response.usage.model_dump(),
                    tool_calls=len(response.tool_calls),
                )
            except Exception as error:
                report.update(status="failed", error_type=type(error).__name__)
            report["duration_seconds"] = round(perf_counter() - started, 3)
            report["source_database_sha256_after"] = digest(database)
            reports.append(report)
            (root / "results.json").write_text(
                json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(
                json.dumps(
                    {key: value for key, value in report.items() if key != "generated_text"}
                ),
                flush=True,
            )
            if report["status"] != "completed" or not report.get("usable_text"):
                break
    finally:
        close = getattr(provider, "close", None)
        if close is not None:
            await close()
    # Grading is strictly after all requests have ended, not an input to diagnosis.
    cases = {
        case.task_id: case
        for case in load_gaia_cases(
            args.metadata.resolve(),
            args.dataset_root.resolve(),
            require_attachments=False,
        )
    }
    for report in reports:
        if report["status"] != "completed":
            continue
        try:
            data: object = json.loads(report["generated_text"] or "")
        except json.JSONDecodeError:
            data = None
        answer = (
            extract_final_answer(report["generated_text"])
            if args.text_completed_review
            else cast(dict[str, Any], data).get("final_answer")
            if isinstance(data, dict)
            else None
        )
        if isinstance(answer, str):
            report["answer_match"] = gaia_answer_matches(
                extract_final_answer(answer) or answer, cases[report["task_id"]].answer
            )
    (root / "results.json").write_text(
        json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-directory", type=Path, required=True)
    parser.add_argument("--task-id", action="append", required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--text-completed-review", action="store_true")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
