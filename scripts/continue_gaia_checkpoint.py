"""Continue an isolated copy of a safe research or approval checkpoint.

This is a diagnostic continuation, not a fresh independent benchmark score.
Source events/files are never overwritten. No answer or correctness feedback is
sent to the Agent. Only path binding and the new hard budget change in the copy.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any, cast
from uuid import UUID

from my_agent.application.workspace import workspace_binding_key
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.models import ApprovalDecision, RunStatus
from my_agent.evals.gaia import extract_final_answer, gaia_answer_matches, load_gaia_cases
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore, agent_events
from scripts.run_gaia_eval import (
    _code_snapshot_sha256,  # pyright: ignore[reportPrivateUsage]
    filter_benchmark_search_result,
    reviewed_benchmark_source_denial_digest,
    reviewed_readonly_browser_interaction_digest,
    reviewed_sandboxed_command_digest,
    reviewed_unreviewed_denial_digest,
    reviewed_web_download_digest,
    reviewed_web_read_digest,
    reviewed_workspace_image_digest,
)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rebind(value: Any, source: Path, target: Path) -> Any:
    if isinstance(value, str):
        for old, new in (
            (str(source), str(target)),
            (source.as_posix(), target.as_posix()),
            (json.dumps(str(source))[1:-1], json.dumps(str(target))[1:-1]),
        ):
            value = value.replace(old, new)
        return value
    if isinstance(value, list):
        return [rebind(item, source, target) for item in cast(list[Any], value)]
    if isinstance(value, dict):
        return {
            key: rebind(item, source, target) for key, item in cast(dict[str, Any], value).items()
        }
    return value


def checkpoint_rows(
    database: Path, sequence: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    with sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        rows = [
            dict(row) for row in connection.execute("SELECT * FROM agent_events ORDER BY sequence")
        ]
    if len({row["run_id"] for row in rows}) != 1:
        raise ValueError("Expected exactly one source run.")
    if sequence is not None:
        if sequence < 1 or not any(row["sequence"] == sequence for row in rows):
            raise ValueError("Explicit checkpoint sequence must identify an existing event.")
        return [row for row in rows if row["sequence"] <= sequence], sequence
    boundary = next(
        (row["sequence"] for row in rows if row["type"] == "model.failed"
         and json.loads(row["payload"]).get("category") == "terminal_reserve"), None,
    )
    if boundary is None:
        raise ValueError("No pre-synthesis boundary; select an explicit safe checkpoint.")
    cutoff = max(
        row["sequence"]
        for row in rows
        if row["sequence"] < boundary
        and row["type"] in {"tool.completed", "tool.failed", "tool.denied"}
    )
    return [row for row in rows if row["sequence"] <= cutoff], cutoff


async def prepare(
    source: Path,
    output: Path,
    seconds: float,
    *,
    checkpoint_sequence: int | None = None,
) -> tuple[dict[str, Any], UUID, Path]:
    if seconds <= 0 or output.is_relative_to(source) or source.is_relative_to(output):
        raise ValueError("Positive budget and a separate output directory are required.")
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if len(manifest["selected_task_ids"]) != 1:
        raise ValueError("Only a single-task checkpoint is supported.")
    task_id = manifest["selected_task_ids"][0]
    UUID(task_id)
    source_case = source / "cases" / task_id
    source_db = source_case / "events.db"
    rows, cutoff = checkpoint_rows(source_db, checkpoint_sequence)
    source_digest = sha(source_db)
    source_store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{source_db.as_posix()}")
    try:
        source_events = await source_store.load(UUID(rows[0]["run_id"]))
    finally:
        await source_store.close()
    checkpoint = reduce_run([event for event in source_events if event.sequence <= cutoff])
    if checkpoint.status not in {RunStatus.RUNNING, RunStatus.PAUSED}:
        raise ValueError("Checkpoint must be running or awaiting approval, not terminal.")
    if checkpoint.pending_model_call_id is not None or (
        checkpoint.pending_tool_call is not None
        and (checkpoint.status != RunStatus.PAUSED or checkpoint.pending_approval_id is None)
    ):
        raise ValueError("Checkpoint contains an unresolved model or active tool call.")
    source_workspace = (source_case / "workspace").resolve()
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    case_root = output / "cases" / task_id
    workspace = case_root / "workspace"
    # Prevent symlink traversal into unrelated data while preserving all evidence.
    if any(path.is_symlink() for path in source_workspace.rglob("*")):
        raise ValueError("Source workspace contains a symlink; inspect before copying.")
    shutil.copytree(source_workspace, workspace)
    target_store = SqlAlchemyEventStore(
        f"sqlite+aiosqlite:///{(case_root / 'events.db').as_posix()}"
    )
    await target_store.initialize()
    deadline = datetime.now(UTC) + timedelta(seconds=seconds)
    for row in rows:
        payload = rebind(json.loads(row["payload"]), source_workspace, workspace)
        if row["type"] == "run.started":
            payload["workspace_key"] = workspace_binding_key(workspace)
            payload["workspace_root"] = str(workspace)
            payload["budget"].update(
                max_turns=200,
                max_wall_time_seconds=seconds,
                deadline_at=deadline.isoformat(),
                terminal_synthesis_enabled=False,
            )
        row["payload"] = payload
        row["occurred_at"] = datetime.fromisoformat(row["occurred_at"])
    try:
        async with target_store.engine.begin() as connection:
            await connection.execute(agent_events.insert(), rows)
    finally:
        await target_store.close()
    if sha(source_db) != source_digest:
        raise RuntimeError("Source database changed during checkpoint preparation.")
    manifest.update(
        source_run_directory=str(source),
        source_database_sha256=source_digest,
        source_checkpoint_sequence=cutoff,
        imported_event_count=len(rows),
        checkpoint_state=checkpoint.status.value,
        checkpoint_selection="explicit_safe_boundary" if checkpoint_sequence else "pre_synthesis",
        workspace_copy_caveat="Full workspace copied; files may postdate event cutoff.",
        diagnostic_continuation=True,
        independent_benchmark_score=False,
        terminal_synthesis_enabled=False,
        additional_max_seconds=seconds,
        max_seconds=seconds,
        max_turns=200,
        copied_run_id=rows[0]["run_id"],
        model_timeout_seconds=120,
        started_at=datetime.now(UTC).isoformat(),
        source_code_snapshot_sha256=manifest.get("code_snapshot_sha256"),
        code_snapshot_sha256=_code_snapshot_sha256(),
        checkpoint_budget_deadline=deadline.isoformat(),
        modifications_to_imported_events=["workspace path rebinding", "new hard run budget"],
        source_workspace=str(source_workspace),
        continuation_workspace=str(workspace),
    )
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest, UUID(rows[0]["run_id"]), workspace


async def run(args: argparse.Namespace) -> None:
    source, output = args.source.resolve(), args.output.resolve()
    manifest, run_id, workspace = await prepare(
        source, output, args.max_seconds, checkpoint_sequence=args.checkpoint_sequence,
    )
    task_id = manifest["selected_task_ids"][0]
    settings = Settings(
        provider=manifest["provider"],
        model=manifest["model"],
        workspace=workspace,
        database_url=f"sqlite+aiosqlite:///{(workspace.parent / 'events.db').as_posix()}",
        max_turns=200,
        max_wall_time_seconds=args.max_seconds,
        terminal_synthesis_enabled=False,
        model_timeout_seconds=120,
        network_allowed_domains=manifest["network_allowed_domains"],
        web_search_backend=manifest["web_search_backend"],
        sandbox_backend=manifest["sandbox_backend"],
        sandbox_wsl_python_environment=manifest["sandbox_wsl_python_environment"],
    )
    components = await build_container(
        settings,
        web_search_result_filter=lambda result: filter_benchmark_search_result(
            result,
            task_id,
            workspace.parent / "search_source_exclusions.jsonl",
        ),
    )
    started = perf_counter()
    approvals, denials = 0, 0
    try:
        before = await components.service.get(run_id)
        if before.state.pending_model_call_id:
            raise ValueError("Checkpoint is not between resolved tool/model calls.")
        if before.state.status == RunStatus.PAUSED:
            view = before
        else:
            if before.state.pending_tool_call:
                raise ValueError("Checkpoint contains an active tool call.")
            view = await components.service.recover(run_id)
        for _ in range(800):
            integrity = reviewed_benchmark_source_denial_digest(view, task_id)
            allowed = (
                None
                if integrity
                else (
                    reviewed_web_read_digest(
                        view,
                        web_search_backend=settings.resolved_web_search_backend,
                    )
                    or reviewed_web_download_digest(view, workspace)
                    or reviewed_workspace_image_digest(view, workspace)
                    or reviewed_readonly_browser_interaction_digest(view, workspace)
                    or reviewed_sandboxed_command_digest(view, settings.sandbox_backend)
                )
            )
            denied = integrity or (reviewed_unreviewed_denial_digest(view) if not allowed else None)
            digest = allowed or denied
            if digest is None:
                break
            decision = ApprovalDecision.APPROVE if allowed else ApprovalDecision.DENY
            approvals += int(allowed is not None)
            denials += int(denied is not None)
            view = await components.service.resume(run_id, decision, action_digest=digest)
    finally:
        await components.close()
    # Gold is used only for local scoring after all model/tool execution has ended.
    case = next(
        case
        for case in load_gaia_cases(
            Path(manifest["metadata"]),
            Path(manifest["dataset_root"]),
            require_attachments=False,
        )
        if case.task_id == task_id
    )
    answer = extract_final_answer(view.state.output)
    new_events = [
        event for event in view.events if event.sequence > manifest["source_checkpoint_sequence"]
    ]
    result = {
        "task_id": task_id,
        "level": case.level,
        "model": settings.resolved_model,
        "run_id": str(run_id),
        "status": view.state.status.value,
        "correct": view.state.status.value == "completed"
        and answer is not None
        and gaia_answer_matches(answer, case.answer),
        "format_ok": answer is not None,
        "diagnostic_continuation": True,
        "duration_ms": round((perf_counter() - started) * 1000, 2),
        "input_tokens": view.state.usage.input_tokens,
        "output_tokens": view.state.usage.output_tokens,
        "new_model_requests": sum(event.type.value == "model.started" for event in new_events),
        "new_terminal_reserve_events": sum(
            event.payload.get("category") == "terminal_reserve" for event in new_events
        ),
        "reviewed_approvals": approvals,
        "reviewed_denials": denials,
        "source_database_unchanged": sha(source / "cases" / task_id / "events.db")
        == manifest["source_database_sha256"],
    }
    (output / "results.json").write_text(
        json.dumps({"cases": [result]}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output / "predictions.jsonl").write_text(
        json.dumps({"task_id": task_id, "model_answer": answer or ""}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--max-seconds", type=float, default=18000)
    parser.add_argument("--checkpoint-sequence", type=int,
                        help="Explicit safe event boundary, including an approval pause.")
    asyncio.run(run(parser.parse_args()))
