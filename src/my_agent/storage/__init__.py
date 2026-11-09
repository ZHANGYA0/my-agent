"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.storage.in_memory_event_store import InMemoryEventStore
    from my_agent.storage.projecting_store import ProjectingEventStore
    from my_agent.storage.projection_protocol import ConversationSearchHit, ProjectionStore
    from my_agent.storage.protocol import ConcurrencyError, EventStore
    from my_agent.storage.sqlalchemy_projections import SqlAlchemyProjectionStore
    from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore

_EXPORTS = {
    "ConcurrencyError": "my_agent.storage.protocol",
    "ConversationSearchHit": "my_agent.storage.projection_protocol",
    "EventStore": "my_agent.storage.protocol",
    "InMemoryEventStore": "my_agent.storage.in_memory_event_store",
    "ProjectingEventStore": "my_agent.storage.projecting_store",
    "ProjectionStore": "my_agent.storage.projection_protocol",
    "SqlAlchemyEventStore": "my_agent.storage.sqlalchemy_store",
    "SqlAlchemyProjectionStore": "my_agent.storage.sqlalchemy_projections",
}

__all__ = [
    "ConcurrencyError",
    "ConversationSearchHit",
    "EventStore",
    "InMemoryEventStore",
    "ProjectingEventStore",
    "ProjectionStore",
    "SqlAlchemyEventStore",
    "SqlAlchemyProjectionStore",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
