from __future__ import annotations

from uuid import uuid4

from my_agent.domain.events import AgentEvent, EventType
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.storage.projecting_store import ProjectingEventStore
from my_agent.storage.projection_protocol import ConversationSearchHit


class _FaultInjectingProjection:
    def __init__(self) -> None:
        self.fail = True
        self.applied: list[AgentEvent] = []

    async def apply(self, event: AgentEvent) -> None:
        if self.fail:
            raise RuntimeError("injected projection failure")
        self.applied.append(event)

    async def rebuild(self, events: list[AgentEvent]) -> None:
        if self.fail:
            raise RuntimeError("injected projection failure")
        self.applied = list(events)

    async def search_conversations(
        self,
        query: str,
        *,
        limit: int = 20,
        include_restricted: bool = False,
    ) -> list[ConversationSearchHit]:
        del query, limit, include_restricted
        return []


async def test_projection_failure_never_duplicates_or_rolls_back_source_event() -> None:
    source = InMemoryEventStore()
    projection = _FaultInjectingProjection()
    store = ProjectingEventStore(source, projection)
    run_id = uuid4()

    event = await store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "hello", "instructions": "", "model": "demo"},
        expected_sequence=0,
    )

    assert await source.load(run_id) == [event]
    assert store.projection_status.dirty is True
    assert store.projection_status.last_error_type == "RuntimeError"

    projection.fail = False
    await store.rebuild_projections()

    assert projection.applied == [event]
    assert store.projection_status.dirty is False
    assert len(await source.load(run_id)) == 1


async def test_startup_synchronization_applies_facts_without_clearing_projection() -> None:
    source = InMemoryEventStore()
    projection = _FaultInjectingProjection()
    projection.fail = False
    store = ProjectingEventStore(source, projection)
    run_id = uuid4()
    event = await source.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "hello", "instructions": "", "model": "demo"},
        expected_sequence=0,
    )
    sentinel = AgentEvent(
        run_id=uuid4(),
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "existing", "instructions": "", "model": "demo"},
    )
    projection.applied = [sentinel]

    await store.synchronize_projections()

    assert projection.applied == [sentinel, event]
    assert store.projection_status.dirty is False
