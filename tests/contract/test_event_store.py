from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from my_agent.domain.events import EventType
from my_agent.storage.memory import InMemoryEventStore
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

    with pytest.raises(ConcurrencyError):
        await event_store.append(
            run_id, EventType.RUN_FAILED, {"error": "late writer"}, expected_sequence=1
        )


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
        assert revision == "0001"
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
        with pytest.raises(ConcurrencyError):
            await store.append(
                run_id,
                EventType.RUN_FAILED,
                {"error": "stale writer"},
                expected_sequence=1,
            )
    finally:
        await store.close()
