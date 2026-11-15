from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy import event as sql_event

from my_agent.domain.events import EventType, SensitivityLevel
from my_agent.domain.models import RunStatus
from my_agent.evals.models import EvalRecord
from my_agent.evals.repository import EventBackedEvalRecorder
from my_agent.storage.projecting_store import ProjectingEventStore
from my_agent.storage.sqlalchemy_projections import (
    ProjectionGapError,
    SqlAlchemyProjectionStore,
    message_projections,
    projection_cursors,
)
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore, agent_events


async def _projection_store(
    database_url: str,
) -> tuple[SqlAlchemyEventStore, SqlAlchemyProjectionStore, ProjectingEventStore]:
    source = SqlAlchemyEventStore(database_url)
    await source.initialize()
    projections = SqlAlchemyProjectionStore(source.engine)
    store = ProjectingEventStore(source, projections)
    await store.rebuild_projections()
    return source, projections, store


async def _append_run(store: ProjectingEventStore) -> tuple[object, object]:
    run_id = uuid4()
    conversation_id = uuid4()
    call_id = str(uuid4())
    approval_id = uuid4()
    call = {"call_id": call_id, "name": "write_text_file", "arguments": {"path": "a.txt"}}
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {
            "input": "Find ALPHA in this conversation",
            "instructions": "",
            "model": "demo",
        },
        expected_sequence=0,
        conversation_id=conversation_id,
    )
    await store.append(
        run_id,
        EventType.TOOL_PROPOSED,
        {"call": call},
        expected_sequence=1,
        conversation_id=conversation_id,
    )
    await store.append(
        run_id,
        EventType.TOOL_APPROVAL_REQUIRED,
        {"call": call, "risk_level": "r2", "stage": "approval"},
        expected_sequence=2,
        conversation_id=conversation_id,
        approval_id=approval_id,
    )
    await store.append(
        run_id,
        EventType.TOOL_APPROVED,
        {"call": call, "stage": "approval", "source": "user"},
        expected_sequence=3,
        conversation_id=conversation_id,
        approval_id=approval_id,
    )
    await store.append(
        run_id,
        EventType.TOOL_STARTED,
        {"call": call},
        expected_sequence=4,
        conversation_id=conversation_id,
    )
    await store.append(
        run_id,
        EventType.TOOL_COMPLETED,
        {"call": call, "output": "written"},
        expected_sequence=5,
        conversation_id=conversation_id,
    )
    await store.append(
        run_id,
        EventType.MESSAGE_COMPLETED,
        {"role": "assistant", "content": "ALPHA was found"},
        expected_sequence=6,
        conversation_id=conversation_id,
        sensitivity=SensitivityLevel.RESTRICTED,
    )
    await store.append(
        run_id,
        EventType.RUN_COMPLETED,
        {"output": "ALPHA was found"},
        expected_sequence=7,
        conversation_id=conversation_id,
    )
    return run_id, conversation_id


async def test_sqlite_projections_search_and_rebuild_from_unchanged_events(
    tmp_path: Path,
) -> None:
    source, projections, store = await _projection_store(
        f"sqlite+aiosqlite:///{(tmp_path / 'projection.db').as_posix()}"
    )
    try:
        await _append_run(store)
        original_events = await source.load_all()

        assert await projections.counts() == {
            "runs": 1,
            "messages": 2,
            "tool_calls": 1,
            "approvals": 1,
            "eval_records": 0,
            "artifacts": 0,
            "artifact_references": 0,
        }
        public_hits = await projections.search_conversations("alpha")
        assert len(public_hits) == 1
        assert public_hits[0].role == "user"
        all_hits = await projections.search_conversations("alpha", include_restricted=True)
        assert {hit.role for hit in all_hits} == {"user", "assistant"}

        async with source.engine.begin() as connection:
            await connection.execute(delete(message_projections))
        assert (await projections.counts())["messages"] == 0

        await store.rebuild_projections()
        assert (await projections.counts())["messages"] == 2
        assert await source.load_all() == original_events
        assert store.projection_status.dirty is False
    finally:
        await store.close()


async def test_eval_record_is_an_event_backed_projection(tmp_path: Path) -> None:
    _source, projections, store = await _projection_store(
        f"sqlite+aiosqlite:///{(tmp_path / 'eval.db').as_posix()}"
    )
    now = datetime.now(UTC)
    source_run_id = uuid4()
    record = EvalRecord(
        task_id="projection-rebuild",
        task_version=1,
        run_id=source_run_id,
        started_at=now,
        ended_at=now,
        duration_ms=2.5,
        runtime_snapshot={"runtime": "test", "api_key": "TEST-SHOULD-NOT-PERSIST"},
        environment_snapshot={"source": "test", "password": "TEST-SHOULD-NOT-PERSIST"},
        final_status=RunStatus.COMPLETED,
        final_output="not persisted in the query projection",
        trajectory=[],
        grader_passed=True,
        grader_evidence=["projection rebuilt"],
    )
    try:
        event = await EventBackedEvalRecorder(store).record(record)

        assert event.type == EventType.EVAL_RECORDED
        assert event.payload["source_run_id"] == str(source_run_id)
        assert "final_output" not in event.payload
        assert "TEST-SHOULD-NOT-PERSIST" not in event.model_dump_json()
        assert (await projections.counts())["eval_records"] == 1
        assert (await projections.counts())["messages"] == 0

        await store.rebuild_projections()
        assert (await projections.counts())["eval_records"] == 1
    finally:
        await store.close()


async def test_startup_skips_projected_history_with_one_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, projections, store = await _projection_store(
        f"sqlite+aiosqlite:///{(tmp_path / 'incremental.db').as_posix()}"
    )
    try:
        await _append_run(store)
        statements: list[str] = []

        def capture(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
            statements.append(statement)

        async def reject_full_history() -> list[Any]:
            raise AssertionError("Startup must not materialize projected history")

        monkeypatch.setattr(source, "load_all", reject_full_history)
        sql_event.listen(source.engine.sync_engine, "before_cursor_execute", capture)
        await store.synchronize_projections()
        assert len(statements) == 1
        assert "agent_events" in statements[0]
        assert (await projections.counts())["messages"] == 2
    finally:
        await store.close()


async def test_startup_catches_up_partial_and_new_runs_and_is_idempotent(tmp_path: Path) -> None:
    source, projections, store = await _projection_store(
        f"sqlite+aiosqlite:///{(tmp_path / 'catch-up.db').as_posix()}"
    )
    try:
        await _append_run(store)
        partial, fresh = uuid4(), uuid4()
        await store.append(partial, EventType.RUN_STARTED, {"input": "partial", "model": "demo"})
        await source.append(
            partial,
            EventType.MESSAGE_COMPLETED,
            {"role": "assistant", "content": "caught up partial"},
        )
        await source.append(partial, EventType.RUN_COMPLETED, {"output": "caught up partial"})
        await source.append(fresh, EventType.RUN_STARTED, {"input": "new", "model": "demo"})
        await source.append(fresh, EventType.RUN_FAILED, {"error": "fixture"})
        before = await source.load_all()
        await store.synchronize_projections()
        counts = await projections.counts()
        assert counts["runs"] == 3
        assert counts["messages"] == 5
        assert await projections.search_conversations("caught up partial")
        await store.synchronize_projections()
        assert await projections.counts() == counts
        assert await source.load_all() == before
    finally:
        await store.close()


async def test_startup_recovers_absent_projection_cursors(tmp_path: Path) -> None:
    source, projections, store = await _projection_store(
        f"sqlite+aiosqlite:///{(tmp_path / 'missing-cursors.db').as_posix()}"
    )
    try:
        await _append_run(store)
        counts = await projections.counts()
        async with source.engine.begin() as connection:
            await connection.execute(delete(projection_cursors))
        await store.synchronize_projections()
        assert await projections.counts() == counts
        assert store.projection_status.dirty is False
    finally:
        await store.close()


async def test_incremental_sync_rejects_event_gaps_and_keeps_dirty_status(tmp_path: Path) -> None:
    source, _projections, store = await _projection_store(
        f"sqlite+aiosqlite:///{(tmp_path / 'gap.db').as_posix()}"
    )
    try:
        run_id = uuid4()
        await source.append(run_id, EventType.RUN_STARTED, {"input": "fixture", "model": "demo"})
        await source.append(run_id, EventType.MESSAGE_DELTA, {"delta": "lost"})
        await source.append(
            run_id, EventType.MESSAGE_COMPLETED, {"role": "assistant", "content": "later"}
        )
        async with source.engine.begin() as connection:
            await connection.execute(
                delete(agent_events).where(
                    agent_events.c.run_id == str(run_id),
                    agent_events.c.sequence == 2,
                )
            )
        with pytest.raises(ProjectionGapError):
            await store.synchronize_projections()
        assert store.projection_status.dirty
        assert [e.sequence for e in await source.load(run_id)] == [1, 3]
    finally:
        await store.close()


@pytest.mark.skipif(
    "MY_AGENT_TEST_POSTGRES_URL" not in os.environ,
    reason="MY_AGENT_TEST_POSTGRES_URL is not configured",
)
async def test_postgres_projection_semantics_match_sqlite() -> None:
    source, projections, store = await _projection_store(os.environ["MY_AGENT_TEST_POSTGRES_URL"])
    try:
        run_id, _ = await _append_run(store)
        assert (await projections.counts())["tool_calls"] >= 1
        assert any(event.run_id == run_id for event in await source.load_all())
        await store.rebuild_projections()
        assert await projections.search_conversations("alpha")
    finally:
        await store.close()
