"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.policy.default import DefaultPolicyEngine
    from my_agent.policy.protocol import PolicyDecision, PolicyEngine, PolicyOutcome

_EXPORTS = {
    "DefaultPolicyEngine": "my_agent.policy.default",
    "PolicyDecision": "my_agent.policy.protocol",
    "PolicyEngine": "my_agent.policy.protocol",
    "PolicyOutcome": "my_agent.policy.protocol",
}

__all__ = [
    "DefaultPolicyEngine",
    "PolicyDecision",
    "PolicyEngine",
    "PolicyOutcome",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
