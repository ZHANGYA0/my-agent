from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.application.workspace import workspace_binding_key
from my_agent.domain.events import EventType
from my_agent.domain.models import ActionPreview, RunBudget, RunStatus, ToolCall
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from scripts.continue_gaia_checkpoint import prepare, rebind, sha


def test_rebind_handles_embedded_json_without_changing_other_content(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "copy"
    original = {"output": json.dumps({"image": str(source / "page.png"), "value": 17}),
                "url": "https://example.org/report.pdf", "relative": "page.png"}
    result = rebind(original, source, target)
    assert json.loads(result["output"])["image"] == str(target / "page.png")
    assert json.loads(result["output"])["value"] == 17
    assert result["url"] == original["url"]
    assert result["relative"] == original["relative"]
    assert str(source) in json.loads(original["output"])["image"]


@pytest.mark.asyncio
async def test_checkpoint_copy_preserves_source_and_resumes_before_forced_answer(
    tmp_path: Path,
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
        await store.append(run_id, EventType.RUN_STARTED, {
            "input": "Original question", "model": "test", "instructions": "Original rules",
            "workspace_path": ".", "workspace_key": workspace_binding_key(workspace),
            "workspace_root": str(workspace),
            "budget": RunBudget(max_wall_time_seconds=300).model_dump(mode="json"),
        })
        await store.append(run_id, EventType.TOOL_COMPLETED, {
            "call": {"call_id": "read-1", "name": "read", "arguments": {}},
            "output": json.dumps({"path": str(workspace / "evidence.txt"), "value": 17}),
        })
        await store.append(run_id, EventType.MODEL_FAILED,
                           {"category": "terminal_reserve"}, model_call_id=uuid4())
        await store.append(run_id, EventType.RUN_COMPLETED, {"output": "forced answer"})
    finally:
        await store.close()
    (source / "manifest.json").write_text(json.dumps({"selected_task_ids": [task_id]}),
                                          encoding="utf-8")
    digest = sha(database)

    manifest, copied_id, copied_workspace = await prepare(source, output, 1800)

    assert copied_id == run_id
    assert manifest["source_checkpoint_sequence"] == 2
    assert sha(database) == digest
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
    assert state.budget is not None and not state.budget.terminal_synthesis_enabled
    assert state.budget.deadline_at is not None and state.budget.deadline_at > datetime.now(UTC)
    assert state.workspace_key == workspace_binding_key(copied_workspace)
    assert "forced answer" not in json.dumps([event.payload for event in events])
    assert json.loads(events[1].payload["output"])["path"] == str(
        copied_workspace / "evidence.txt"
    )


@pytest.mark.asyncio
async def test_explicit_checkpoint_keeps_pending_approval_not_later_denial(tmp_path: Path) -> None:
    source, output = tmp_path / "source", tmp_path / "continuation"
    task_id, run_id, approval_id = str(uuid4()), uuid4(), uuid4()
    workspace = source / "cases" / task_id / "workspace"
    workspace.mkdir(parents=True)
    database = workspace.parent / "events.db"
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{database.as_posix()}")
    call = ToolCall(call_id="archive", name="web_archive_search",
                    arguments={"url": "http://example.org/report"})
    preview = ActionPreview(summary="Query archive", action_digest="a" * 64,
                            details={"tool": call.name, "arguments": call.arguments,
                                     "resource_scopes": ["network:http:read"]})
    await store.initialize()
    try:
        await store.append(run_id, EventType.RUN_STARTED, {
            "input": "Original task", "model": "test", "instructions": "Original rules",
            "workspace_key": workspace_binding_key(workspace), "workspace_root": str(workspace),
            "budget": RunBudget().model_dump(mode="json"),
        })
        await store.append(run_id, EventType.TOOL_ACTION_PREVIEWED, {
            "call": call.model_dump(mode="json"),
            "action_digest": preview.action_digest,
            "preview": preview.model_dump(mode="json"),
        })
        await store.append(run_id, EventType.TOOL_APPROVAL_REQUIRED, {
            "call": call.model_dump(mode="json"), "stage": "approval",
            "action_digest": preview.action_digest,
            "preview": preview.model_dump(mode="json"),
        }, approval_id=approval_id)
        await store.append(run_id, EventType.RUN_PAUSED, {"reason": "tool_approval_required"},
                           approval_id=approval_id)
        await store.append(run_id, EventType.TOOL_DENIED, {
            "call": call.model_dump(mode="json"), "reason": "old harness denial",
            "action_digest": preview.action_digest, "stage": "approval",
        }, approval_id=approval_id)
    finally:
        await store.close()
    (source / "manifest.json").write_text(json.dumps({"selected_task_ids": [task_id]}),
                                          encoding="utf-8")
    digest = sha(database)
    manifest, copied_id, copied_workspace = await prepare(
        source, output, 18000, checkpoint_sequence=4,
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
