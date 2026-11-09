"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.composition.bootstrap import (
        ApplicationComponents,
        RuntimeContainer,
        build_container,
    )
    from my_agent.composition.settings import Settings

_EXPORTS = {
    "ApplicationComponents": "my_agent.composition.bootstrap",
    "RuntimeContainer": "my_agent.composition.bootstrap",
    "Settings": "my_agent.composition.settings",
    "build_container": "my_agent.composition.bootstrap",
}

__all__ = [
    "ApplicationComponents",
    "RuntimeContainer",
    "Settings",
    "build_container",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
