"""Optional, bounded local OCR for text-heavy workspace images."""

from __future__ import annotations

import asyncio
import hashlib
from importlib import import_module
from io import BytesIO
from pathlib import Path
from typing import Any, cast

from PIL import Image

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.tools.builtin.files import read_bytes_bounded
from my_agent.tools.builtin.images import MAX_IMAGE_BYTES, ViewImageTool
from my_agent.tools.protocol import ToolExecutionContext


class ReadImageTextTool:
    """OCR supplements vision; its text is never treated as an exact transcript."""

    def __init__(self) -> None:
        self._engine: Any = None

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="read_image_text",
            description=(
                "Extract visible text from a workspace PNG, JPEG, or WebP image using local "
                "OCR. Returns line text, confidence, and pixel boxes with paging. Use for "
                "text-heavy screenshots; cross-check fractions, subscripts, and ambiguous "
                "characters against view_image. Repeated lines remain separate. Optional "
                "region uses original-image pixel coordinates."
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
                    "offset": {"type": "integer", "minimum": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 40},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "sha256": {"type": "string"},
                    "width": {"type": "integer"},
                    "height": {"type": "integer"},
                    "region": {"type": ["object", "null"]},
                    "lines": {"type": "array"},
                    "total_lines": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "next_offset": {"type": ["integer", "null"]},
                    "warning": {"type": "string"},
                },
                "required": [
                    "path",
                    "sha256",
                    "width",
                    "height",
                    "region",
                    "lines",
                    "total_lines",
                    "offset",
                    "next_offset",
                    "warning",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read"],
            max_concurrency=1,
            timeout_seconds=120,
            max_result_bytes=30_000,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._execute_sync, arguments, context)

    def _execute_sync(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        validated = ViewImageTool.describe_image(arguments, context)
        image_input = cast(dict[str, Any], validated["image_input"])
        raw = read_bytes_bounded(
            Path(str(image_input["source_path"])),
            MAX_IMAGE_BYTES,
            "Image exceeds 10 MiB limit.",
        )
        if hashlib.sha256(raw).hexdigest() != image_input["sha256"]:
            raise ValueError("Image changed while preparing OCR; retry the read.")
        region = cast(dict[str, int] | None, arguments.get("region"))
        with Image.open(BytesIO(raw)) as image:
            rgb = image.convert("RGB")
            if region is not None:
                x, y = region["x"], region["y"]
                rgb = rgb.crop((x, y, x + region["width"], y + region["height"]))
        if self._engine is None:
            self._engine = import_module("rapidocr").RapidOCR()
        array = import_module("numpy").asarray(rgb)
        recognized = self._engine(array)
        raw_texts = getattr(recognized, "txts", None)
        texts = tuple(raw_texts) if raw_texts is not None else ()
        boxes = getattr(recognized, "boxes", None)
        raw_scores = getattr(recognized, "scores", None)
        scores = tuple(raw_scores) if raw_scores is not None else ()
        offset = int(arguments.get("offset", 0))
        limit = min(40, int(arguments.get("limit", 20)))
        if offset < 0 or limit < 1:
            raise ValueError("OCR offset and limit must be positive.")
        lines: list[dict[str, Any]] = []
        for index in range(offset, min(len(texts), offset + limit)):
            points = (
                cast(list[list[float]], boxes[index])
                if boxes is not None and index < len(boxes)
                else []
            )
            x_offset = region["x"] if region is not None else 0
            y_offset = region["y"] if region is not None else 0
            box = [
                [round(float(point[0])) + x_offset, round(float(point[1])) + y_offset]
                for point in points
            ]
            lines.append(
                {
                    "index": index,
                    "text": str(texts[index])[:500],
                    "confidence": round(float(scores[index]), 3) if index < len(scores) else None,
                    "box": box,
                }
            )
        next_offset = offset + len(lines) if offset + len(lines) < len(texts) else None
        return {
            "path": validated["path"],
            "sha256": image_input["sha256"],
            "width": image_input["width"],
            "height": image_input["height"],
            "region": region,
            "lines": lines,
            "total_lines": len(texts),
            "offset": offset,
            "next_offset": next_offset,
            "warning": "OCR may misread mathematical layout; verify ambiguous text in the image.",
        }
