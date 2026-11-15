"""Image references and request limits; no file reads or image mutation here."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, ModelRequest


def image_references(item: ModelInputItem) -> list[dict[str, Any]]:
    if item.kind != "tool_result" or item.is_error:
        return []
    if item.name not in {"view_image", "view_pdf_page", "read_document"}:
        return []
    try:
        data: object = decode_tool_result(item.content or "{}")
    except (ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    payload = cast(dict[str, Any], data)
    if item.name == "read_document":
        pages: object = payload.get("document_images")
        if not isinstance(pages, list):
            return []
        return [
            {"path": payload.get("path"), **cast(dict[str, Any], page)}
            for page in cast(list[object], pages)
            if isinstance(page, dict)
            and isinstance(cast(dict[str, Any], page).get("image_input"), dict)
        ]
    return [payload] if isinstance(payload.get("image_input"), dict) else []


def image_recovery_locations(item: ModelInputItem) -> list[dict[str, Any]]:
    """Small locations survive pixel removal; never include image_input itself."""
    locations: list[dict[str, Any]] = []
    for ref in image_references(item):
        image = cast(dict[str, Any], ref["image_input"])
        locations.append(
            {
                key: value
                for key, value in {
                    "path": ref.get("path"),
                    "page": ref.get("page"),
                    "rendered_path": ref.get("rendered_path"),
                    "source_path": image.get("source_path"),
                    "sha256": image.get("sha256"),
                    "region": image.get("region"),
                }.items()
                if value is not None
            }
        )
    return locations


def estimated_request_bytes(request: ModelRequest) -> int:
    # Base64 expands binary bytes by ~4/3. Leave room for provider wire wrappers.
    size = len(json.dumps(request.model_dump(mode="json"), ensure_ascii=True).encode("utf-8"))
    size += 16_384
    for item in request.items:
        for ref in image_references(item):
            image = cast(dict[str, Any], ref["image_input"])
            binary_size = _nonnegative_int(image.get("total_bytes"), 10 * 1024 * 1024)
            region = image.get("region")
            if isinstance(region, dict):
                # Crops are re-encoded as PNG; source JPEG size is not an upper bound.
                crop = cast(dict[str, Any], region)
                width = _nonnegative_int(crop.get("width"), 5000)
                height = _nonnegative_int(crop.get("height"), 5000)
                binary_size = width * height * 4
                binary_size += binary_size // 100 + 4096
            size += 4 * ((max(0, binary_size) + 2) // 3) + 256
    return size


def _nonnegative_int(value: object, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return default


@dataclass(frozen=True, slots=True)
class ContextMediaLimits:
    """Only verified provider limits; None means unknown, not unlimited support."""

    max_image_count: int | None = None
    max_request_bytes: int | None = None

    def fits(self, request: ModelRequest) -> bool:
        if self.max_image_count is not None:
            count = sum(len(image_references(item)) for item in request.items)
            if count > self.max_image_count:
                return False
        return self.max_request_bytes is None or (
            estimated_request_bytes(request) <= self.max_request_bytes
        )
