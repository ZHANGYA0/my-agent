"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.tools.executor import (
        DefaultToolExecutor,
        ToolArgumentsError,
        ToolExecutionError,
    )
    from my_agent.tools.protocol import AgentTool, ToolExecutionContext
    from my_agent.tools.registry import ToolRegistry

_EXPORTS = {
    "AgentTool": "my_agent.tools.protocol",
    "DefaultToolExecutor": "my_agent.tools.executor",
    "ToolArgumentsError": "my_agent.tools.executor",
    "ToolExecutionContext": "my_agent.tools.protocol",
    "ToolExecutionError": "my_agent.tools.executor",
    "ToolRegistry": "my_agent.tools.registry",
}

__all__ = [
    "AgentTool",
    "DefaultToolExecutor",
    "ToolArgumentsError",
    "ToolExecutionContext",
    "ToolExecutionError",
    "ToolRegistry",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
