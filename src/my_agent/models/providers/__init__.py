"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.models.providers.compatible import OpenAICompatibleChatProvider
    from my_agent.models.providers.deepseek import DeepSeekResponsesProvider
    from my_agent.models.providers.demo import DemoProvider
    from my_agent.models.providers.openai import OpenAIResponsesProvider
    from my_agent.models.providers.volcengine import VolcengineResponsesProvider

_EXPORTS = {
    "DeepSeekResponsesProvider": "my_agent.models.providers.deepseek",
    "DemoProvider": "my_agent.models.providers.demo",
    "OpenAICompatibleChatProvider": "my_agent.models.providers.compatible",
    "OpenAIResponsesProvider": "my_agent.models.providers.openai",
    "VolcengineResponsesProvider": "my_agent.models.providers.volcengine",
}

__all__ = [
    "DeepSeekResponsesProvider",
    "DemoProvider",
    "OpenAICompatibleChatProvider",
    "OpenAIResponsesProvider",
    "VolcengineResponsesProvider",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
