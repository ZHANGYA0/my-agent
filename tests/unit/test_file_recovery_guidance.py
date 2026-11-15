from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.domain.models import ToolCall
from my_agent.tools.builtin.files import STRUCTURE_LOSS_WARNING, InspectFileTool, ReadTextFileTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


@pytest.mark.asyncio
async def test_jsonld_uses_json_parser_without_changing_source(tmp_path: Path) -> None:
    raw = b'{"@context":"https://schema.org","@id":"urn:example:record"}'
    path = tmp_path / "record.jsonld"
    path.write_bytes(raw)
    executor = DefaultToolExecutor(ToolRegistry([InspectFileTool()]))
    result = json.loads(
        await executor.execute(
            ToolCall(call_id="read", name="inspect_file", arguments={"path": path.name}),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    )
    assert result["file_type"] == "json"
    assert result["media_type"] == "application/ld+json"
    assert json.loads(result["content"])["@id"] == "urn:example:record"
    assert path.read_bytes() == raw


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,data,tool,code,next_action",
    [
        (
            "legacy.xls",
            b"PRIVATE-CONTENT",
            "inspect_file",
            "unsupported_file_format",
            "read_document",
        ),
        ("data.bin", b"PRIVATE-CONTENT\x00", "read_text_file", "binary_text_read", "inspect_file"),
        ("invalid.txt", b"PRIVATE-CONTENT\xff", "read_text_file", "invalid_text_encoding", "UTF-8"),
        ("invalid.txt", b"PRIVATE-CONTENT\xff", "inspect_file", "invalid_text_encoding", "UTF-8"),
    ],
)
async def test_known_file_errors_retain_safe_actionable_category(
    tmp_path: Path,
    name: str,
    data: bytes,
    tool: str,
    code: str,
    next_action: str,
) -> None:
    (tmp_path / name).write_bytes(data)
    executor = DefaultToolExecutor(ToolRegistry([InspectFileTool(), ReadTextFileTool()]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(call_id="read", name=tool, arguments={"path": name}),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    summary = caught.value.public_summary
    assert f"[{code}]" in summary
    assert next_action in summary
    assert "PRIVATE-CONTENT" not in summary


def test_structure_warning_explicitly_covers_mathematical_typesetting() -> None:
    for feature in ("equations", "fractions", "superscripts", "subscripts"):
        assert feature in STRUCTURE_LOSS_WARNING
    assert "No images are attached" in STRUCTURE_LOSS_WARNING
