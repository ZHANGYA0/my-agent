from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from uuid import uuid4

import pytest
from pypdf import PdfWriter

from my_agent.domain.models import ModelInputItem
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.tools.builtin.pdf_pages import ViewPdfPageTool
from my_agent.tools.protocol import ToolExecutionContext


@pytest.mark.asyncio
async def test_pdf_page_view_renders_bounded_image_for_model(tmp_path: Path) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=300)
    writer.add_blank_page(width=200, height=300)
    stream = io.BytesIO()
    writer.write(stream)
    (tmp_path / "pages.pdf").write_bytes(stream.getvalue())
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    result = await ViewPdfPageTool().execute({"path": "pages.pdf", "page": 2}, context)

    assert result["path"] == "pages.pdf"
    assert result["page"] == 2
    assert result["page_count"] == 2
    assert result["image_input"]["media_type"] == "image/png"
    assert result["dpi"] == 120
    assert result["rotate_degrees"] == 0
    assert (tmp_path / result["rendered_path"]).is_file()
    item = ModelInputItem.tool_result("call-pdf", "view_pdf_page", json.dumps(result))
    converted = OpenAIResponsesProvider._to_openai_item(item)
    assert converted["output"][1]["type"] == "input_image"

    with pytest.raises(ValueError, match="out of range"):
        await ViewPdfPageTool().execute({"path": "pages.pdf", "page": 3}, context)
    with pytest.raises(ValueError, match="positive integer"):
        await ViewPdfPageTool().execute({"path": "pages.pdf", "page": 0}, context)

    detailed = await ViewPdfPageTool().execute(
        {"path": "pages.pdf", "page": 2, "dpi": 240, "rotate_degrees": 90},
        context,
    )
    assert detailed["image_input"]["width"] == 1000
    assert detailed["image_input"]["height"] == 667
    assert detailed["dpi"] == 240
    assert detailed["rotate_degrees"] == 90
    for arguments in (
        {"dpi": 241},
        {"dpi": True},
        {"rotate_degrees": 45},
        {"rotate_degrees": True},
    ):
        with pytest.raises(ValueError):
            await ViewPdfPageTool().execute({"path": "pages.pdf", "page": 2, **arguments}, context)


@pytest.mark.asyncio
async def test_high_resolution_pdf_still_rejects_excessive_pixel_budget(tmp_path: Path) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=3000, height=3000)
    stream = io.BytesIO()
    writer.write(stream)
    (tmp_path / "large.pdf").write_bytes(stream.getvalue())
    with pytest.raises(ValueError, match="pixel render limit"):
        await ViewPdfPageTool().execute(
            {"path": "large.pdf", "page": 1, "dpi": 240},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert not await asyncio.to_thread(lambda: list(tmp_path.glob("*.png")))
