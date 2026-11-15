"""Internal state-only reads; original EventStore audit reads remain complete.

The reducer does not consume MODEL_STARTED payloads. They archive complete
requests (often repeating images and long prefixes), not additional history.
Omit those payloads only in this derived view; never mutate or replace facts.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType
from my_agent.storage.protocol import EventStore


@runtime_checkable
class NativeStateReader(Protocol):
    async def load_for_state(
        self,
        run_id: UUID,
        *,
        after_sequence: int = 0,
    ) -> list[AgentEvent]: ...

    async def load_conversation_for_state(self, conversation_id: UUID) -> list[AgentEvent]: ...


def state_events(events: list[AgentEvent]) -> list[AgentEvent]:
    """Fallback for non-SQL stores, without modifying their stored event objects."""
    return [
        event.model_copy(update={"payload": {}}) if event.type == EventType.MODEL_STARTED else event
        for event in events
    ]


async def read_run_state_events(
    source: EventStore,
    run_id: UUID,
    *,
    after_sequence: int = 0,
) -> list[AgentEvent]:
    if isinstance(source, NativeStateReader):
        return await source.load_for_state(run_id, after_sequence=after_sequence)
    events = (
        await source.load_after(run_id, after_sequence)
        if after_sequence
        else await source.load(run_id)
    )
    return state_events(events)


async def read_conversation_state_events(
    source: EventStore,
    conversation_id: UUID,
) -> list[AgentEvent]:
    if isinstance(source, NativeStateReader):
        return await source.load_conversation_for_state(conversation_id)
    return state_events(await source.load_conversation(conversation_id))


class RuntimeStateReader:
    """Read-only reducer input, deliberately not an audit EventStore interface."""

    def __init__(self, source: EventStore) -> None:
        self._source = source

    async def load(self, run_id: UUID) -> list[AgentEvent]:
        return await read_run_state_events(self._source, run_id)

    async def load_after(self, run_id: UUID, sequence: int) -> list[AgentEvent]:
        return await read_run_state_events(self._source, run_id, after_sequence=sequence)

    async def load_conversation(self, conversation_id: UUID) -> list[AgentEvent]:
        return await read_conversation_state_events(self._source, conversation_id)
