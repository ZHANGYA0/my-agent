"""Provider 无关的保守 Token 估算."""

from __future__ import annotations

import json
import math

from my_agent.domain.models import ConversationItem, ModelRequest


class HeuristicTokenEstimator:
    """按字符数和结构开销估算 Token, 用于触发压缩而非计费."""

    def __init__(self, *, characters_per_token: float = 3.0, item_overhead: int = 6) -> None:
        if characters_per_token <= 0:
            raise ValueError("characters_per_token must be positive.")
        self._characters_per_token = characters_per_token
        self._item_overhead = item_overhead

    def estimate_items(self, items: list[ConversationItem]) -> int:
        return sum(self._estimate_item(item) for item in items)

    def estimate_request(self, request: ModelRequest) -> int:
        instructions = math.ceil(len(request.instructions) / self._characters_per_token)
        tools = math.ceil(
            len(json.dumps([tool.model_dump(mode="json") for tool in request.tools]))
            / self._characters_per_token
        )
        return instructions + tools + self.estimate_items(request.items)

    def _estimate_item(self, item: ConversationItem) -> int:
        rendered = item.model_dump_json(exclude_none=True, exclude_defaults=True)
        return self._item_overhead + math.ceil(len(rendered) / self._characters_per_token)
