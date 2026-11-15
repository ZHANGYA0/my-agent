from __future__ import annotations

import os
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from my_agent.domain.events import CURRENT_EVENT_SCHEMA_VERSION, EventType, SensitivityLevel
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.storage.protocol import ConcurrencyError, EventStore
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore


@pytest.fixture(params=["memory", "sqlite"])
async def event_store(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[EventStore]:
    if request.param == "memory":
        store: EventStore = InMemoryEventStore()
    else:
        database = (tmp_path / "events.db").as_posix()
        sql_store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{database}")
        await sql_store.initialize()
        store = sql_store
    try:
        yield store
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_event_store_preserves_order_and_checks_sequence(event_store: EventStore) -> None:
    run_id = uuid4()
    first = await event_store.append(
        run_id, EventType.RUN_STARTED, {"input": "hello"}, expected_sequence=0
    )
    second = await event_store.append(
        run_id, EventType.RUN_COMPLETED, {"output": "done"}, expected_sequence=1
    )

    loaded = await event_store.load(run_id)
    assert [event.id for event in loaded] == [first.id, second.id]
    assert [event.sequence for event in loaded] == [1, 2]
    assert first.parent_event_id is None
    assert second.parent_event_id == first.id
    assert first.sensitivity == SensitivityLevel.SENSITIVE
    assert second.schema_version == CURRENT_EVENT_SCHEMA_VERSION
    assert [event.id for event in await event_store.load_after(run_id, 1)] == [second.id]
    assert await event_store.load_after(run_id, 2) == []
    latest = await event_store.load_latest(run_id)
    assert latest is not None and latest.id == second.id
    assert await event_store.load_latest(uuid4()) is None

    with pytest.raises(ConcurrencyError):
        await event_store.append(
            run_id, EventType.RUN_FAILED, {"error": "late writer"}, expected_sequence=1
        )
    with pytest.raises(ConcurrencyError, match="terminal"):
        await event_store.append(run_id, EventType.TURN_STARTED, {"turn": 2}, expected_sequence=2)


@pytest.mark.asyncio
async def test_artifact_event_requires_content_address(event_store: EventStore) -> None:
    run_id = uuid4()
    await event_store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "artifact"},
        expected_sequence=0,
    )
    payload = {
        "sha256": "a" * 64,
        "total_bytes": 1,
        "media_type": "text/plain",
        "filename": "a.txt",
        "source_kind": "uploaded",
        "source_call_id": "upload",
    }
    with pytest.raises(ConcurrencyError, match="requires artifact_id"):
        await event_store.append(
            run_id,
            EventType.ARTIFACT_CREATED,
            payload,
            expected_sequence=1,
        )

    event = await event_store.append(
        run_id,
        EventType.ARTIFACT_CREATED,
        payload,
        expected_sequence=1,
        artifact_id=f"sha256:{'a' * 64}",
    )
    assert event.artifact_id == f"sha256:{'a' * 64}"


@pytest.mark.asyncio
async def test_budget_exhaustion_is_a_store_terminal(event_store: EventStore) -> None:
    run_id = uuid4()
    await event_store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "x", "model": "test", "instructions": "safe"},
        expected_sequence=0,
    )
    await event_store.append(
        run_id,
        EventType.RUN_BUDGET_EXHAUSTED,
        {"dimension": "turns", "limit": 1, "observed": 1},
        expected_sequence=1,
    )

    with pytest.raises(ConcurrencyError, match="terminal"):
        await event_store.append(run_id, EventType.TURN_STARTED, {"turn": 2}, expected_sequence=2)


@pytest.mark.asyncio
async def test_sql_store_records_alembic_revision(tmp_path: Path) -> None:
    database = (tmp_path / "migrated.db").as_posix()
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{database}")
    await store.initialize()
    try:
        async with store.engine.connect() as connection:
            revision = (
                await connection.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar_one()
        assert revision == "0007"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_event_store_rejects_missing_required_correlation_id(
    event_store: EventStore,
) -> None:
    run_id = uuid4()
    await event_store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "correlation", "model": "test", "instructions": "safe"},
    )

    with pytest.raises(ConcurrencyError, match="requires model_call_id"):
        await event_store.append(run_id, EventType.MODEL_STARTED, {"model": "test"})


@pytest.mark.asyncio
async def test_event_store_loads_conversation_and_rejects_branches(
    event_store: EventStore,
) -> None:
    conversation_id = uuid4()
    root_run_id = uuid4()
    child_run_id = uuid4()
    await event_store.append(
        root_run_id,
        EventType.RUN_STARTED,
        {"input": "root", "model": "test", "instructions": "safe"},
        expected_sequence=0,
        conversation_id=conversation_id,
    )
    await event_store.append(
        child_run_id,
        EventType.RUN_STARTED,
        {"input": "child", "model": "test", "instructions": "safe"},
        expected_sequence=0,
        conversation_id=conversation_id,
        parent_run_id=root_run_id,
    )

    loaded = await event_store.load_conversation(conversation_id)
    assert {event.run_id for event in loaded} == {root_run_id, child_run_id}
    assert all(event.conversation_id == conversation_id for event in loaded)
    root = next(event for event in loaded if event.run_id == root_run_id)
    child = next(event for event in loaded if event.run_id == child_run_id)
    assert child.parent_event_id == root.id

    with pytest.raises(ConcurrencyError):
        await event_store.append(
            uuid4(),
            EventType.RUN_STARTED,
            {"input": "branch", "model": "test", "instructions": "safe"},
            expected_sequence=0,
            conversation_id=conversation_id,
            parent_run_id=root_run_id,
        )


@pytest.mark.asyncio
async def test_migration_backfills_phase0_events_as_single_run_conversations(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "legacy.db"
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY);
            INSERT INTO alembic_version(version_num) VALUES ('0001');
            CREATE TABLE agent_events (
                run_id VARCHAR(36) NOT NULL,
                sequence INTEGER NOT NULL,
                id VARCHAR(36) NOT NULL UNIQUE,
                type VARCHAR(80) NOT NULL,
                payload JSON NOT NULL,
                occurred_at DATETIME NOT NULL,
                schema_version INTEGER NOT NULL,
                PRIMARY KEY (run_id, sequence)
            );
            """
        )
        run_id = uuid4()
        event_id = uuid4()
        connection.execute(
            "INSERT INTO agent_events VALUES (?, 1, ?, 'run.started', ?, ?, 1)",
            (
                str(run_id),
                str(event_id),
                '{"input":"legacy","model":"demo","instructions":"safe"}',
                "2026-01-01T00:00:00+00:00",
            ),
        )
        completed_id = uuid4()
        connection.execute(
            "INSERT INTO agent_events VALUES (?, 2, ?, 'run.completed', ?, ?, 1)",
            (
                str(run_id),
                str(completed_id),
                '{"output":"legacy done"}',
                "2026-01-01T00:00:01+00:00",
            ),
        )

    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{database_path.as_posix()}")
    await store.initialize()
    try:
        events = await store.load_conversation(run_id)
        assert len(events) == 2
        assert events[0].run_id == run_id
        assert events[0].conversation_id == run_id
        assert events[0].schema_version == 1
        assert events[0].parent_event_id is None
        assert events[1].parent_event_id == events[0].id
        assert all(event.model_call_id is None for event in events)
        assert all(event.approval_id is None for event in events)
        assert all(event.sensitivity == SensitivityLevel.SENSITIVE for event in events)
    finally:
        await store.close()


@pytest.mark.skipif(
    "MY_AGENT_TEST_POSTGRES_URL" not in os.environ,
    reason="requires a real PostgreSQL URL",
)
@pytest.mark.asyncio
async def test_real_postgres_implements_event_store_contract() -> None:
    store = SqlAlchemyEventStore(os.environ["MY_AGENT_TEST_POSTGRES_URL"])
    await store.initialize()
    try:
        run_id = uuid4()
        first = await store.append(
            run_id,
            EventType.RUN_STARTED,
            {"input": "postgres", "model": "contract", "instructions": "contract"},
            expected_sequence=0,
        )
        second = await store.append(
            run_id,
            EventType.RUN_COMPLETED,
            {"output": "done"},
            expected_sequence=1,
        )

        assert [event.id for event in await store.load(run_id)] == [first.id, second.id]
        assert [event.id for event in await store.load_after(run_id, 1)] == [second.id]
        latest = await store.load_latest(run_id)
        assert latest is not None and latest.id == second.id
        with pytest.raises(ConcurrencyError):
            await store.append(
                run_id,
                EventType.RUN_FAILED,
                {"error": "stale writer"},
                expected_sequence=1,
            )
    finally:
        await store.close()
