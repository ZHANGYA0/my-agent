from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.application.workspace import workspace_binding_key
from my_agent.domain.events import EventType
from my_agent.domain.models import ActionPreview, RunBudget, RunStatus, ToolCall
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from scripts.continue_gaia_checkpoint import prepare, rebind, recover_recorded_reasoning, sha

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _reasoning_row(
    sequence: int,
    kind: str,
    payload: dict[str, Any],
    call: str | None = None,
) -> dict[str, Any]:
    return {
        "sequence": sequence,
        "type": kind,
        "payload": json.dumps(payload),
        "model_call_id": call,
    }


def test_stream_recovery_correlates_turns_without_public_text_or_source_mutation() -> None:
    rows = [
        _reasoning_row(1, "model.started", {"turn_id": "turn-1"}, "model-1"),
        _reasoning_row(
            2, "message.delta", {"turn_id": "turn-1", "kind": "reasoning", "delta": "recorded "}
        ),
        _reasoning_row(3, "message.delta", {"turn_id": "turn-1", "delta": "public answer"}),
        _reasoning_row(
            4, "message.delta", {"turn_id": "turn-1", "kind": "reasoning", "delta": "text"}
        ),
        _reasoning_row(
            5, "model.completed", {"reasoning": None, "reasoning_id": "rs_1"}, "model-1"
        ),
        _reasoning_row(6, "model.started", {"turn_id": "turn-2"}, "model-2"),
        _reasoning_row(
            7, "message.delta", {"turn_id": "turn-2", "kind": "reasoning", "delta": "incomplete"}
        ),
        _reasoning_row(8, "model.failed", {}, "model-2"),
    ]
    original = json.dumps(rows)
    copied, metadata = recover_recorded_reasoning(rows)

    assert json.dumps(rows) == original
    assert json.loads(copied[4]["payload"])["reasoning"] == "recorded text"
    assert json.loads(copied[4]["payload"])["reasoning_id"] == "rs_1"
    assert len(metadata["recovered_calls"]) == 1
    assert metadata["recovered_calls"][0]["delta_events"] == 2
    assert metadata["recovered_calls"][0]["characters"] == len("recorded text")
    assert "recorded text" not in json.dumps(metadata)


def test_stream_recovery_never_synthesizes_missing_reasoning_or_overwrites_existing() -> None:
    rows = [
        _reasoning_row(1, "model.started", {"turn_id": "turn-1"}, "model-1"),
        _reasoning_row(2, "model.completed", {"reasoning": None}, "model-1"),
        _reasoning_row(3, "model.completed", {"reasoning": "already preserved"}, "model-2"),
    ]
    copied, metadata = recover_recorded_reasoning(rows)

    assert copied == rows
    assert metadata["recovered_calls"] == []
    assert metadata["completed_without_recorded_reasoning"] == 1
    assert metadata["existing_reasoning_unchanged"] == 1


@pytest.mark.parametrize("ambiguous_turn", [False, True])
def test_stream_recovery_rejects_failed_or_ambiguous_completed_calls(
    ambiguous_turn: bool,
) -> None:
    rows = [
        _reasoning_row(1, "model.started", {"turn_id": "turn-1"}, "model-1"),
        _reasoning_row(
            2,
            "message.delta",
            {"turn_id": "turn-1", "kind": "reasoning", "delta": "not safely attributable"},
        ),
    ]
    rows.append(
        _reasoning_row(3, "model.started", {"turn_id": "turn-1"}, "model-2")
        if ambiguous_turn
        else _reasoning_row(3, "model.failed", {}, "model-1")
    )
    rows.append(_reasoning_row(4, "model.completed", {"reasoning": None}, "model-1"))
    with pytest.raises(ValueError, match="ambiguous or failed"):
        recover_recorded_reasoning(rows)


def test_rebind_handles_embedded_json_without_changing_other_content(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "copy"
    original = {
        "output": json.dumps({"image": str(source / "page.png"), "value": 17}),
        "url": "https://example.org/report.pdf",
        "relative": "page.png",
    }
    result = rebind(original, source, target)
    assert json.loads(result["output"])["image"] == str(target / "page.png")
    assert json.loads(result["output"])["value"] == 17
    assert result["url"] == original["url"]
    assert result["relative"] == original["relative"]
    assert str(source) in json.loads(original["output"])["image"]


@pytest.mark.asyncio
@pytest.mark.parametrize("relocate_source", [False, True])
@pytest.mark.parametrize("model_override", [None, "deepseek-v4.1-flash"])
@pytest.mark.parametrize("provider_override", [None, "deepseek"])
async def test_checkpoint_copy_preserves_source_and_resumes_before_forced_answer(
    tmp_path: Path,
    relocate_source: bool,
    model_override: str | None,
    provider_override: str | None,
) -> None:
    source, output = tmp_path / "source", tmp_path / "continuation"
    task_id, run_id = str(uuid4()), uuid4()
    workspace = source / "cases" / task_id / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "evidence.txt").write_text("original evidence", encoding="utf-8")
    database = workspace.parent / "events.db"
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{database.as_posix()}")
    await store.initialize()
    try:
        await store.append(
            run_id,
            EventType.RUN_STARTED,
            {
                "input": "Original question",
                "model": "deepseek-v4.1-flash",
                "provider": "volcengine",
                "instructions": "Original rules",
                "workspace_path": ".",
                "workspace_key": workspace_binding_key(workspace),
                "workspace_root": str(workspace),
                "budget": RunBudget(
                    max_wall_time_seconds=300, max_output_tokens_per_call=131072
                ).model_dump(mode="json"),
            },
        )
        await store.append(
            run_id,
            EventType.TOOL_COMPLETED,
            {
                "call": {"call_id": "read-1", "name": "read", "arguments": {}},
                "output": json.dumps({"path": str(workspace / "evidence.txt"), "value": 17}),
            },
        )
        await store.append(
            run_id, EventType.MODEL_FAILED, {"category": "terminal_reserve"}, model_call_id=uuid4()
        )
        await store.append(run_id, EventType.RUN_COMPLETED, {"output": "forced answer"})
    finally:
        await store.close()
    (source / "manifest.json").write_text(
        json.dumps(
            {
                "selected_task_ids": [task_id],
                "provider": "volcengine",
                "model": "deepseek-v4.1-flash",
            }
        ),
        encoding="utf-8",
    )
    digest = sha(database)
    if relocate_source:
        relocated_source = tmp_path / "source-relocated"
        shutil.copytree(source, relocated_source)
        source = relocated_source

    with pytest.raises(ValueError, match="verified Volcengine model profile"):
        await prepare(source, tmp_path / "invalid-model", 1800, model_override="unknown-model")
    assert not (tmp_path / "invalid-model").exists()
    manifest, copied_id, copied_workspace = await prepare(
        source,
        output,
        1800,
        model_override=model_override,
        provider_override=provider_override,
    )

    assert copied_id == run_id
    assert manifest["source_checkpoint_sequence"] == 2
    assert manifest["continuation_script_sha256"] == sha(
        PROJECT_ROOT / "scripts" / "continue_gaia_checkpoint.py"
    )
    assert sha(database) == digest
    assert sha(source / "cases" / task_id / "events.db") == digest
    assert (workspace / "evidence.txt").read_text() == "original evidence"
    assert (copied_workspace / "evidence.txt").read_text() == "original evidence"
    copied_store = SqlAlchemyEventStore(
        f"sqlite+aiosqlite:///{(copied_workspace.parent / 'events.db').as_posix()}"
    )
    try:
        events = await copied_store.load(copied_id)
    finally:
        await copied_store.close()
    assert len(events) == 2
    state = reduce_run(events)
    assert state.status == RunStatus.RUNNING
    assert state.output is None
    assert state.instructions == "Original rules"
    assert state.model == "deepseek-v4.1-flash"
    assert manifest["source_model"] == "deepseek-v4.1-flash"
    assert manifest["source_provider"] == "volcengine"
    assert manifest["provider"] == (provider_override or "volcengine")
    assert events[0].payload["provider"] == manifest["provider"]
    assert manifest["model_override"] == model_override
    assert state.budget is not None and not state.budget.terminal_synthesis_enabled
    assert state.budget.max_output_tokens_per_call == (
        65536 if model_override or provider_override else 131072
    )
    if model_override or provider_override:
        assert (
            "authorized model override and verified model output budget"
            in (manifest["modifications_to_imported_events"])
        )
    else:
        assert manifest["modifications_to_imported_events"] == [
            "workspace path rebinding",
            "new hard run budget",
        ]
    assert state.budget.deadline_at is not None and state.budget.deadline_at > datetime.now(UTC)
    assert state.workspace_key == workspace_binding_key(copied_workspace)
    assert "forced answer" not in json.dumps([event.payload for event in events])
    assert json.loads(events[1].payload["output"])["path"] == str(copied_workspace / "evidence.txt")


@pytest.mark.asyncio
async def test_explicit_checkpoint_keeps_pending_approval_not_later_denial(tmp_path: Path) -> None:
    source, output = tmp_path / "source", tmp_path / "continuation"
    task_id, run_id, approval_id = str(uuid4()), uuid4(), uuid4()
    workspace = source / "cases" / task_id / "workspace"
    workspace.mkdir(parents=True)
    database = workspace.parent / "events.db"
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{database.as_posix()}")
    call = ToolCall(
        call_id="archive", name="web_archive_search", arguments={"url": "http://example.org/report"}
    )
    preview = ActionPreview(
        summary="Query archive",
        action_digest="a" * 64,
        details={
            "tool": call.name,
            "arguments": call.arguments,
            "resource_scopes": ["network:http:read"],
        },
    )
    await store.initialize()
    try:
        await store.append(
            run_id,
            EventType.RUN_STARTED,
            {
                "input": "Original task",
                "model": "test",
                "instructions": "Original rules",
                "workspace_key": workspace_binding_key(workspace),
                "workspace_root": str(workspace),
                "budget": RunBudget().model_dump(mode="json"),
            },
        )
        await store.append(
            run_id,
            EventType.TOOL_ACTION_PREVIEWED,
            {
                "call": call.model_dump(mode="json"),
                "action_digest": preview.action_digest,
                "preview": preview.model_dump(mode="json"),
            },
        )
        await store.append(
            run_id,
            EventType.TOOL_APPROVAL_REQUIRED,
            {
                "call": call.model_dump(mode="json"),
                "stage": "approval",
                "action_digest": preview.action_digest,
                "preview": preview.model_dump(mode="json"),
            },
            approval_id=approval_id,
        )
        await store.append(
            run_id,
            EventType.RUN_PAUSED,
            {"reason": "tool_approval_required"},
            approval_id=approval_id,
        )
        await store.append(
            run_id,
            EventType.TOOL_DENIED,
            {
                "call": call.model_dump(mode="json"),
                "reason": "old harness denial",
                "action_digest": preview.action_digest,
                "stage": "approval",
            },
            approval_id=approval_id,
        )
    finally:
        await store.close()
    (source / "manifest.json").write_text(
        json.dumps({"selected_task_ids": [task_id]}), encoding="utf-8"
    )
    digest = sha(database)
    manifest, copied_id, copied_workspace = await prepare(
        source,
        output,
        18000,
        checkpoint_sequence=4,
    )
    copied_store = SqlAlchemyEventStore(
        f"sqlite+aiosqlite:///{(copied_workspace.parent / 'events.db').as_posix()}"
    )
    try:
        events = await copied_store.load(copied_id)
    finally:
        await copied_store.close()
    state = reduce_run(events)
    assert manifest["checkpoint_state"] == "paused"
    assert state.status == RunStatus.PAUSED and state.pending_tool_call == call
    assert state.pending_approval_id == approval_id
    assert state.pending_action_preview == preview
    assert not any(event.type == EventType.TOOL_DENIED for event in events)
    assert sha(database) == digest
    with pytest.raises(ValueError, match="not terminal"):
        # A finished run must not be silently reopened by the cloning utility.
        reopened = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{database.as_posix()}")
        try:
            await reopened.append(run_id, EventType.RUN_COMPLETED, {"output": "done"})
        finally:
            await reopened.close()
        await prepare(source, tmp_path / "bad-copy", 18000, checkpoint_sequence=6)
