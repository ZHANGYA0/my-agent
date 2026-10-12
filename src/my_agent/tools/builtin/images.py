"""Bounded workspace image inspection for vision-capable model adapters."""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any, cast

from PIL import Image, UnidentifiedImageError

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.tools.builtin.files import read_bytes_bounded, resolve_workspace_path
from my_agent.tools.protocol import ToolExecutionContext

MAX_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_PIXELS = 25_000_000
_IMAGE_MEDIA_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


class ViewImageTool:
    """Select an image without inserting binary data into event history."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="view_image",
            description=(
                "Open a PNG, JPEG, or WebP image in the workspace and show its pixels to "
                "the active vision model on the next turn. Use this for image attachments, "
                "diagrams, screenshots, and visually encoded text. For small details, pass "
                "region with pixel x/y/width/height to view a crop. For dense exact text, "
                "cross-check with read_image_text when available. Use visible axis labels "
                "and orientation rather than assuming a conventional layout. Do not use "
                "inspect_file or read_text_file for image bytes."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "region": {
                        "type": "object",
                        "properties": {
                            "x": {"type": "integer", "minimum": 0},
                            "y": {"type": "integer", "minimum": 0},
                            "width": {"type": "integer", "minimum": 1},
                            "height": {"type": "integer", "minimum": 1},
                        },
                        "required": ["x", "y", "width", "height"],
                        "additionalProperties": False,
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "image_input": {
                        "type": "object",
                        "properties": {
                            "source_path": {"type": "string"},
                            "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                            "media_type": {"enum": list(_IMAGE_MEDIA_TYPES.values())},
                            "total_bytes": {"type": "integer", "minimum": 1},
                            "width": {"type": "integer", "minimum": 1},
                            "height": {"type": "integer", "minimum": 1},
                            "region": {"type": "object"},
                        },
                        "required": [
                            "source_path",
                            "sha256",
                            "media_type",
                            "total_bytes",
                            "width",
                            "height",
                        ],
                        "additionalProperties": False,
                    },
                },
                "required": ["path", "image_input"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read"],
            max_concurrency=4,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self.describe_image, arguments, context)

    @staticmethod
    def describe_image(arguments: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        requested = str(arguments["path"])
        target = resolve_workspace_path(context.workspace, requested)
        raw = read_bytes_bounded(target, MAX_IMAGE_BYTES, "Image exceeds 10 MiB limit.")
        if not raw:
            raise ValueError("Image is empty.")
        try:
            with Image.open(target) as image:
                media_type = _IMAGE_MEDIA_TYPES.get(image.format or "")
                width, height = image.size
                if media_type is None:
                    raise ValueError("Unsupported image format; expected PNG, JPEG, or WebP.")
                if width * height > _MAX_PIXELS:
                    raise ValueError("Image exceeds 25 million pixel limit.")
                image.verify()
        except (UnidentifiedImageError, OSError) as error:
            raise ValueError("Invalid image file.") from error
        region: object = arguments.get("region")
        if region is not None:
            if not isinstance(region, dict):
                raise ValueError("Image region requires integer x, y, width, and height.")
            typed_region = cast(dict[str, object], region)
            if any(
                not isinstance(typed_region.get(key), int)
                or isinstance(typed_region.get(key), bool)
                for key in ("x", "y", "width", "height")
            ):
                raise ValueError("Image region requires integer x, y, width, and height.")
            x, y = cast(int, typed_region["x"]), cast(int, typed_region["y"])
            crop_width = cast(int, typed_region["width"])
            crop_height = cast(int, typed_region["height"])
            if x < 0 or y < 0 or crop_width < 1 or crop_height < 1:
                raise ValueError("Image region must have nonnegative origin and positive size.")
            if x + crop_width > width or y + crop_height > height:
                raise ValueError(
                    f"Image region exceeds image bounds ({width}x{height} pixels): "
                    f"x={x}, y={y}, width={crop_width}, height={crop_height}. "
                    "Use original-image coordinates and keep the entire region inside "
                    f"0<=x<{width}, 0<=y<{height}."
                )
        return {
            "path": requested,
            "image_input": {
                "source_path": str(target),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "media_type": media_type,
                "total_bytes": len(raw),
                "width": width,
                "height": height,
                **({"region": region} if region is not None else {}),
            },
        }
