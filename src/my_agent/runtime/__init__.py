"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.runtime.invariants import EventStreamInvariantError, validate_run_events
    from my_agent.runtime.loop import AgentLoop, RunOptions
    from my_agent.runtime.protocol import AgentRuntime
    from my_agent.runtime.reducer import reduce_events, reduce_run

_EXPORTS = {
    "AgentLoop": "my_agent.runtime.loop",
    "AgentRuntime": "my_agent.runtime.protocol",
    "EventStreamInvariantError": "my_agent.runtime.invariants",
    "RunOptions": "my_agent.runtime.loop",
    "reduce_events": "my_agent.runtime.reducer",
    "reduce_run": "my_agent.runtime.reducer",
    "validate_run_events": "my_agent.runtime.invariants",
}

__all__ = [
    "AgentLoop",
    "AgentRuntime",
    "EventStreamInvariantError",
    "RunOptions",
    "reduce_events",
    "reduce_run",
    "validate_run_events",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
