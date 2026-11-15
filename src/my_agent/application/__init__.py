"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.application.service import AgentService, RunView

_EXPORTS = {
    "AgentService": "my_agent.application.service",
    "RunView": "my_agent.application.service",
}

__all__ = [
    "AgentService",
    "RunView",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
