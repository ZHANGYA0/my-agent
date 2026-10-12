"""Resume one GAIA case after reviewing an exact, read-only web_fetch URL.

The operator must supply the URL seen in the pending approval preview. This
script never approves command execution, writes, or a different URL.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path
from time import perf_counter
from typing import cast
from urllib.parse import urlsplit
from uuid import UUID

from my_agent.application.service import RunView
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.models import ApprovalDecision
from my_agent.evals.gaia import extract_final_answer, gaia_answer_matches, load_gaia_cases


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-directory", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--expected-url", required=True)
    return parser.parse_args()


def _checked_pending_url(view: RunView, expected_url: str) -> str:
    state = view.state
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if state.status.value != "paused" or call is None or preview is None:
        raise ValueError("Case has no pending approval.")
    if call.name != "web_fetch" or preview.details.get("tool") != "web_fetch":
        raise ValueError("Only a pending web_fetch may be approved here.")
    actual_url = call.arguments.get("url")
    preview_url = cast(dict[str, object], preview.details.get("arguments", {})).get("url")
    parsed = urlsplit(expected_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("Expected URL must be an absolute HTTPS URL.")
    if actual_url != expected_url or preview_url != expected_url:
        raise ValueError("Expected URL does not match the pending call and approval preview.")
    return preview.action_digest


async def run(arguments: argparse.Namespace) -> dict[str, object]:
    run_directory = cast(Path, arguments.run_directory).resolve()
    manifest = json.loads((run_directory / "manifest.json").read_text(encoding="utf-8"))
    report_path = run_directory / "results.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    task_id = cast(str, arguments.task_id)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", task_id):
        raise ValueError("Unsafe task ID.")
    if task_id not in manifest["selected_task_ids"]:
        raise ValueError("Task ID is not in this GAIA run manifest.")
    matching = [row for row in report["cases"] if row["task_id"] == task_id]
    if len(matching) != 1 or matching[0]["status"] != "paused":
        raise ValueError("Task does not have exactly one paused result.")
    row = matching[0]
    task_root = run_directory / "cases" / task_id
    settings = Settings(
        provider=manifest["provider"],
        model=manifest["model"],
        workspace=task_root / "workspace",
        database_url=f"sqlite+aiosqlite:///{(task_root / 'events.db').as_posix()}",
        max_turns=manifest["max_turns"],
        max_wall_time_seconds=manifest["max_seconds"],
        network_allowed_domains=manifest.get("network_allowed_domains", []),
    )
    components = await build_container(settings)
    started = perf_counter()
    try:
        run_id = UUID(row["run_id"])
        before = await components.service.get(run_id)
        digest = _checked_pending_url(before, cast(str, arguments.expected_url))
        after = await components.service.resume(
            run_id, ApprovalDecision.APPROVE, action_digest=digest
        )
    finally:
        await components.close()

    cases = load_gaia_cases(
        Path(manifest["metadata"]),
        Path(manifest["dataset_root"]),
        require_attachments=False,
    )
    case = next(case for case in cases if case.task_id == task_id)
    answer = extract_final_answer(after.state.output)
    status = after.state.status.value
    row.update(
        status=status,
        correct=status == "completed"
        and answer is not None
        and gaia_answer_matches(answer, case.answer),
        format_ok=answer is not None,
        input_tokens=after.state.usage.input_tokens,
        output_tokens=after.state.usage.output_tokens,
        duration_ms=round(row["duration_ms"] + (perf_counter() - started) * 1_000, 2),
        approval_required=status == "paused",
        reviewed_web_approvals=row.get("reviewed_web_approvals", 0) + 1,
    )
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    predictions_path = run_directory / "predictions.jsonl"
    predictions = [
        json.loads(line) for line in predictions_path.read_text(encoding="utf-8").splitlines()
    ]
    for prediction in predictions:
        if prediction["task_id"] == task_id:
            prediction["model_answer"] = answer or ""
    predictions_path.write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in predictions),
        encoding="utf-8",
    )
    return {
        "task_id": task_id,
        "status": status,
        "correct": row["correct"],
        "approval_required": row["approval_required"],
    }


def main() -> None:
    print(json.dumps(asyncio.run(run(parse_args())), ensure_ascii=False))


if __name__ == "__main__":
    main()
