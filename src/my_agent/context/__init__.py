"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.context.builder import DefaultContextBuilder
    from my_agent.context.compactor import ContextSummary, LLMContextCompactor
    from my_agent.context.protocol import (
        ContextBuilder,
        ContextCompactionResult,
        ContextCompactor,
        TokenEstimator,
    )
    from my_agent.context.tokens import HeuristicTokenEstimator

_EXPORTS = {
    "ContextBuilder": "my_agent.context.protocol",
    "ContextCompactionResult": "my_agent.context.protocol",
    "ContextCompactor": "my_agent.context.protocol",
    "ContextSummary": "my_agent.context.compactor",
    "DefaultContextBuilder": "my_agent.context.builder",
    "HeuristicTokenEstimator": "my_agent.context.tokens",
    "LLMContextCompactor": "my_agent.context.compactor",
    "TokenEstimator": "my_agent.context.protocol",
}

__all__ = [
    "ContextBuilder",
    "ContextCompactionResult",
    "ContextCompactor",
    "ContextSummary",
    "DefaultContextBuilder",
    "HeuristicTokenEstimator",
    "LLMContextCompactor",
    "TokenEstimator",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
