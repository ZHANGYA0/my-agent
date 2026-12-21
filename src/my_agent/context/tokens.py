"""Provider 无关的保守 Token 估算."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping

from my_agent.context.media import image_references
from my_agent.domain.models import ModelInputItem, ModelRequest

DEFAULT_IMAGE_TOKEN_BUDGET = 8_192


class HeuristicTokenEstimator:
    """按字符数和结构开销估算 Token, 用于触发压缩而非计费."""

    def __init__(
        self,
        *,
        characters_per_token: float = 3.0,
        item_overhead: int = 6,
        image_token_budgets: Mapping[str, int] | None = None,
    ) -> None:
        if characters_per_token <= 0:
            raise ValueError("characters_per_token must be positive.")
        self._characters_per_token = characters_per_token
        self._item_overhead = item_overhead
        self._image_token_budgets = dict(image_token_budgets or {})
        if any(type(value) is not int or value < 1 for value in self._image_token_budgets.values()):
            raise ValueError("Image token budgets must be positive integers.")

    def estimate_items(self, items: list[ModelInputItem], *, include_media: bool = True) -> int:
        return sum(self._estimate_item(item, include_media=include_media) for item in items)

    def estimate_request(self, request: ModelRequest) -> int:
        instructions = math.ceil(len(request.instructions) / self._characters_per_token)
        tools = math.ceil(
            len(json.dumps([tool.model_dump(mode="json") for tool in request.tools]))
            / self._characters_per_token
        )
        image_tokens = self._image_token_budgets.get(request.model, DEFAULT_IMAGE_TOKEN_BUDGET)
        return (
            instructions
            + tools
            + sum(self._estimate_item(item, image_tokens=image_tokens) for item in request.items)
        )

    def _estimate_item(
        self,
        item: ModelInputItem,
        *,
        include_media: bool = True,
        image_tokens: int = DEFAULT_IMAGE_TOKEN_BUDGET,
    ) -> int:
        rendered = item.model_dump_json(exclude_none=True, exclude_defaults=True)
        estimate = self._item_overhead + math.ceil(len(rendered) / self._characters_per_token)
        if (
            include_media
            and item.kind == "tool_result"
            and item.name in {"view_image", "view_pdf_page", "read_document"}
            and not item.is_error
        ):
            # Binary pixels are materialized only at the provider boundary, so the
            # JSON reference alone substantially undercounts the next request.
            estimate += image_tokens * len(image_references(item))
        return estimate
