from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image

from my_agent.tools.builtin import image_text
from my_agent.tools.builtin.image_text import ReadImageTextTool
from my_agent.tools.protocol import ToolExecutionContext


@pytest.mark.asyncio
async def test_image_text_preserves_duplicate_lines_and_original_coordinates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Image.new("RGB", (100, 80), "white").save(tmp_path / "capture.png")
    monkeypatch.setattr(
        image_text,
        "import_module",
        lambda name: SimpleNamespace(asarray=lambda value: value) if name == "numpy" else None,
    )
    tool = ReadImageTextTool()
    tool._engine = lambda value: SimpleNamespace(
        txts=("30/5", "30/5"),
        scores=(0.99, 0.96),
        boxes=(
            ((0, 0), (20, 0), (20, 10), (0, 10)),
            ((0, 20), (20, 20), (20, 30), (0, 30)),
        ),
    )
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    result = await tool.execute(
        {
            "path": "capture.png",
            "region": {"x": 10, "y": 15, "width": 40, "height": 50},
            "offset": 1,
            "limit": 1,
        },
        context,
    )
    assert result["total_lines"] == 2
    assert result["lines"] == [
        {
            "index": 1,
            "text": "30/5",
            "confidence": 0.96,
            "box": [[10, 35], [30, 35], [30, 45], [10, 45]],
        }
    ]
    assert result["next_offset"] is None


@pytest.mark.asyncio
async def test_image_text_rejects_out_of_bounds_crop(tmp_path: Path) -> None:
    Image.new("RGB", (10, 10), "white").save(tmp_path / "capture.png")
    tool = ReadImageTextTool()
    with pytest.raises(ValueError, match="exceeds image bounds"):
        await tool.execute(
            {"path": "capture.png", "region": {"x": 9, "y": 0, "width": 2, "height": 1}},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
