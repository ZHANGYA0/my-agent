"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.models.errors import ModelProviderError, ProviderErrorKind
    from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
    from my_agent.models.protocol import ModelProvider

_EXPORTS = {
    "ModelGateway": "my_agent.models.gateway",
    "ModelGatewayOptions": "my_agent.models.gateway",
    "ModelProvider": "my_agent.models.protocol",
    "ModelProviderError": "my_agent.models.errors",
    "ProviderErrorKind": "my_agent.models.errors",
}

__all__ = [
    "ModelGateway",
    "ModelGatewayOptions",
    "ModelProvider",
    "ModelProviderError",
    "ProviderErrorKind",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
