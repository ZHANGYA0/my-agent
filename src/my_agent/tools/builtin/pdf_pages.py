"""Render one bounded PDF page as a workspace image for a vision model."""

from __future__ import annotations

import asyncio
import importlib
import os
import tempfile
from pathlib import Path
from typing import Any, cast

from my_agent.domain.models import RiskLevel, ToolSideEffect, ToolSpec
from my_agent.tools.builtin.files import (
    InspectFileTool,
    read_bytes_bounded,
    resolve_workspace_path,
)
from my_agent.tools.builtin.images import ViewImageTool
from my_agent.tools.protocol import ToolExecutionContext

_MAX_PIXELS = 25_000_000
_DEFAULT_DPI = 120


class ViewPdfPageTool:
    """Produce a page PNG without placing image bytes in the event log."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="view_pdf_page",
            description=(
                "Render one page of a workspace PDF and show its pixels to the active vision "
                "model. Use text search/inspection to screen candidates; choose source "
                "images when a conclusion depends on layout or structure. Page numbers "
                "are physical PDF pages including covers, not printed body pagination; "
                "Inspect all relevant pages and retain applicable table headers and "
                "footnotes, including headers on preceding pages. Pages are 1-based. "
                "Only a bounded PNG is written inside the workspace. For dense tables use "
                "dpi up to 240; rotate_degrees can turn sideways scans clockwise. The "
                "25-million-pixel and image-byte limits still apply."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "page": {"type": "integer", "minimum": 1},
                    "dpi": {"type": "integer", "minimum": 72, "maximum": 240},
                    "rotate_degrees": {"type": "integer", "enum": [0, 90, 180, 270]},
                },
                "required": ["path", "page"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "page": {"type": "integer", "minimum": 1},
                    "page_count": {"type": "integer", "minimum": 1},
                    "rendered_path": {"type": "string"},
                    "dpi": {"type": "integer"},
                    "rotate_degrees": {"type": "integer"},
                    "image_input": {"type": "object"},
                },
                "required": [
                    "path",
                    "page",
                    "page_count",
                    "rendered_path",
                    "image_input",
                    "dpi",
                    "rotate_degrees",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R1_WORKSPACE_WRITE,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.WORKSPACE_WRITE,
            resource_scopes=["workspace:read", "workspace:write"],
            max_concurrency=2,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._execute_sync, arguments, context)

    @staticmethod
    def _execute_sync(arguments: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        requested = str(arguments["path"])
        page_number = arguments["page"]
        if not isinstance(page_number, int) or isinstance(page_number, bool) or page_number < 1:
            raise ValueError("PDF page must be a positive integer.")
        dpi = arguments.get("dpi", _DEFAULT_DPI)
        rotation = arguments.get("rotate_degrees", 0)
        if not isinstance(dpi, int) or isinstance(dpi, bool) or not 72 <= dpi <= 240:
            raise ValueError("PDF render dpi must be an integer between 72 and 240.")
        if (
            not isinstance(rotation, int)
            or isinstance(rotation, bool)
            or rotation
            not in {
                0,
                90,
                180,
                270,
            }
        ):
            raise ValueError("PDF rotation must be 0, 90, 180, or 270 degrees.")
        source = resolve_workspace_path(context.workspace, requested)
        if source.suffix.casefold() != ".pdf":
            raise ValueError("Expected a PDF file in the workspace.")
        raw = read_bytes_bounded(
            source,
            InspectFileTool.MAX_PDF_SOURCE_BYTES,
            "PDF exceeds 64 MiB limit.",
        )
        pdfium = importlib.import_module("pypdfium2")
        document = pdfium.PdfDocument(raw)
        page_count = len(document)
        if page_number > page_count:
            raise ValueError(f"PDF has {page_count} pages; page {page_number} is out of range.")
        page = document[page_number - 1]
        width, height = page.get_size()
        scale = dpi / 72
        if width <= 0 or height <= 0 or width * height * scale**2 > _MAX_PIXELS:
            raise ValueError("PDF page exceeds the 25 million pixel render limit.")
        bitmap = page.render(scale=scale, rotation=rotation)
        image = bitmap.to_pil().copy()
        descriptor, output_name = tempfile.mkstemp(
            prefix="pdf-page-", suffix=".png", dir=context.workspace
        )
        output = Path(output_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                image.save(stream, format="PNG")
                stream.flush()
                os.fsync(stream.fileno())
            description = ViewImageTool.describe_image({"path": output.name}, context)
        except Exception:
            output.unlink(missing_ok=True)
            raise
        return {
            "path": requested,
            "page": page_number,
            "page_count": page_count,
            "rendered_path": output.name,
            "dpi": dpi,
            "rotate_degrees": rotation,
            "image_input": cast(dict[str, Any], description["image_input"]),
        }
