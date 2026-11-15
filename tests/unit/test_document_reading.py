from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from docx import Document
from pypdf import PdfWriter

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, RunState, ToolCall
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.builtin.documents import ReadDocumentTool
from my_agent.tools.builtin.files import STRUCTURE_LOSS_WARNING, InspectFileTool
from my_agent.tools.builtin.workspace import SearchWorkspaceTextTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


def _pdf(pages: int = 4) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=300)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


@pytest.mark.asyncio
async def test_document_reader_pairs_bounded_pages_text_and_real_pixels(tmp_path: Path) -> None:
    (tmp_path / "pages.pdf").write_bytes(_pdf())
    tool = ReadDocumentTool()
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    result = await tool.execute({"path": "pages.pdf", "start": 2, "limit": 3}, context)
    assert result["start"] == 2
    assert result["returned_pages"] == 3
    assert result["next_start"] is None
    assert result["source_sha256"] == result["rendered_pdf_sha256"]
    assert "Page 2:" in result["content"]
    assert [page["page"] for page in result["document_images"]] == [2, 3, 4]
    item = ModelInputItem.tool_result("doc", "read_document", json.dumps(result))
    wire = OpenAIResponsesProvider._to_openai_item(item)
    assert sum(part["type"] == "input_image" for part in wire["output"]) == 3
    assert "3/3" in wire["output"][-1]["text"]
    assert all((tmp_path / page["rendered_path"]).is_file() for page in result["document_images"])
    estimator = HeuristicTokenEstimator()
    assert (
        estimator.estimate_items([item]) - estimator.estimate_items([item], include_media=False)
        == 3 * 8192
    )
    for arguments in ({"limit": 4}, {"start": 0}, {"dpi": True}, {"max_chars": 40001}):
        with pytest.raises(ValueError):
            await tool.execute({"path": "pages.pdf", **arguments}, context)
    with pytest.raises(ValueError, match="out of range"):
        await tool.execute({"path": "pages.pdf", "start": 5}, context)
    with pytest.raises(PermissionError):
        await tool.execute({"path": "../private.pdf"}, context)


@pytest.mark.asyncio
async def test_document_image_tampering_is_not_reported_as_attached(tmp_path: Path) -> None:
    (tmp_path / "pages.pdf").write_bytes(_pdf(1))
    result = await ReadDocumentTool().execute(
        {"path": "pages.pdf"}, ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    )
    (tmp_path / result["document_images"][0]["rendered_path"]).write_bytes(b"changed")
    output = OpenAIResponsesProvider._to_openai_item(
        ModelInputItem.tool_result("doc", "read_document", json.dumps(result))
    )["output"]
    assert not any(part["type"] == "input_image" for part in output)
    assert "0/1" in output[-1]["text"]
    assert "Visual verification incomplete" in output[-1]["text"]


class _LargeDocumentReader(ReadDocumentTool):
    async def execute(
        self,
        arguments: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        result = await super().execute(arguments, context)
        result["content"] = "Long extracted evidence " * 1500
        return result


@pytest.mark.asyncio
async def test_large_result_spooling_keeps_document_pixels_for_next_request(tmp_path: Path) -> None:
    (tmp_path / "pages.pdf").write_bytes(_pdf(1))
    registry = ToolRegistry([_LargeDocumentReader()])
    executor = DefaultToolExecutor(
        registry, result_store=LocalToolResultStore(tmp_path / ".my-agent" / "artifacts")
    )
    text = await executor.execute(
        ToolCall(call_id="doc", name="read_document", arguments={"path": "pages.pdf"}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    text = (
        project_tool_result(
            ModelInputItem.tool_result(
                "document",
                "read_document" if "document_images" in json.loads(text) else "inspect_file",
                text,
            ),
            uuid4(),
            None,
        ).content
        or "{}"
    )
    result = decode_tool_result(text)
    assert result["delivery_status"] == "partial"
    assert result["recoverable"] is True
    assert len(result["document_images"]) == 1
    output = OpenAIResponsesProvider._to_openai_item(
        ModelInputItem.tool_result("doc", "read_document", text)
    )["output"]
    assert sum(part["type"] == "input_image" for part in output) == 1


class _OfficeSandbox:
    def __init__(self, root: Path, *, failure: bool = False) -> None:
        self.root = root
        self.failure = failure
        self.requests: list[CommandRequest] = []

    def workspace_path(self, path: Path) -> str:
        return "/workspace/" + path.relative_to(self.root).as_posix()

    async def execute(self, request: CommandRequest) -> CommandResult:
        self.requests.append(request)
        if not self.failure:
            directory = request.arguments[request.arguments.index("--outdir") + 1]
            (self.root / directory.removeprefix("/workspace/") / "source.pdf").write_bytes(_pdf(1))
        return CommandResult(exit_code=0, stdout="", stderr="", timed_out=self.failure)


@pytest.mark.asyncio
async def test_office_uses_sandbox_profile_and_pdf_pages(tmp_path: Path) -> None:
    document = Document()
    document.add_paragraph("Office evidence")
    document.save(tmp_path / "notes.docx")
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    with pytest.raises(RuntimeError, match="networkless"):
        await ReadDocumentTool().execute({"path": "notes.docx"}, context)
    sandbox = _OfficeSandbox(tmp_path)
    result = await ReadDocumentTool(sandbox).execute({"path": "notes.docx"}, context)
    assert result["renderer"] == "LibreOffice+pypdfium2"
    assert result["pagination_basis"].startswith("LibreOffice_converted_pdf_pages")
    assert len(result["document_images"]) == 1
    assert sandbox.requests[0].executable == "libreoffice"
    assert "--headless" in sandbox.requests[0].arguments
    assert sandbox.requests[0].timeout_seconds == 60
    profiles = await asyncio.to_thread(
        lambda: list(tmp_path.glob("document-read-*/profile/user/registrymodifications.xcu"))
    )
    assert "<value>3</value>" in profiles[0].read_text(encoding="utf-8")
    with pytest.raises(RuntimeError, match="no text-only fallback"):
        await ReadDocumentTool(_OfficeSandbox(tmp_path, failure=True)).execute(
            {"path": "notes.docx"}, context
        )


def test_document_pixels_remain_without_builder_page_budget() -> None:
    items = [
        ModelInputItem.tool_result(
            str(index),
            "read_document",
            json.dumps(
                {
                    "path": "source.pdf",
                    "content": "preserved text",
                    "document_images": [
                        {
                            "page": index * 3 + page,
                            "image_input": {"source_path": f"/{index}-{page}.png"},
                        }
                        for page in (1, 2, 3)
                    ],
                }
            ),
        )
        for index in range(3)
    ]
    state = RunState(run_id=uuid4(), model="test", instructions="test", items=items)
    request = DefaultContextBuilder().build(state, [])
    results = [decode_tool_result(item.content or "{}") for item in request.items]
    assert [len(result["document_images"]) for result in results] == [3, 3, 3]
    assert "omitted_image_pages" not in results[0]
    assert results[0]["content"] == "preserved text"
    assert all(
        len(decode_tool_result(item.content or "{}")["document_images"]) == 3 for item in items
    )


def test_text_inspection_leaves_image_choice_to_model_without_attaching_pixels() -> None:
    items = [
        ModelInputItem.message("user", "Read notes.docx"),
        ModelInputItem.tool_call(
            ToolCall(call_id="inspect", name="inspect_file", arguments={"path": "notes.docx"})
        ),
        ModelInputItem.tool_result("inspect", "inspect_file", "text"),
    ]
    state = RunState(run_id=uuid4(), model="test", instructions="test", items=items)
    reader = ReadDocumentTool().spec
    request = DefaultContextBuilder().build(state, [reader])
    assert request.tool_choice == "auto"
    assert request.tools == [reader]
    assert "enum" not in request.tools[0].input_schema["properties"]["path"]
    assert "Call read_document once now" not in request.instructions
    assert not any("document_images" in (item.content or "") for item in request.items)
    state.items.extend(
        [
            ModelInputItem.tool_call(
                ToolCall(call_id="read", name="read_document", arguments={"path": "notes.docx"})
            ),
            ModelInputItem.tool_result(
                "read", "read_document", "rendering unavailable", is_error=True
            ),
        ]
    )
    assert DefaultContextBuilder().build(state, [reader]).tool_choice == "auto"
    # Old-task inspections must not impose image reads on a new unrelated task.
    state.items = [*items[:3], ModelInputItem.message("user", "Explain a concept")]
    assert DefaultContextBuilder().build(state, [reader]).tool_choice == "auto"


@pytest.mark.asyncio
async def test_text_screening_warns_without_rendering_or_warning_on_plain_text(
    tmp_path: Path,
) -> None:
    (tmp_path / "source.pdf").write_bytes(_pdf(1))
    (tmp_path / "plain.txt").write_text("plain content", encoding="utf-8")
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    inspector = InspectFileTool()
    pdf = await inspector.execute({"path": "source.pdf"}, context)
    plain = await inspector.execute({"path": "plain.txt"}, context)
    assert pdf["structure_warning"] == STRUCTURE_LOSS_WARNING
    assert pdf["visual_verification"]["scope"] == "structure_dependent_conclusions"
    assert "rows/columns" in pdf["structure_warning"]
    assert "structure_warning" not in plain
    search = SearchWorkspaceTextTool()
    pdf_search = await search.execute({"path": "source.pdf", "query": "absent"}, context)
    plain_search = await search.execute({"path": "plain.txt", "query": "plain"}, context)
    assert pdf_search["structure_warning"] == STRUCTURE_LOSS_WARNING
    assert "structure_warning" not in plain_search
    assert not await asyncio.to_thread(lambda: list(tmp_path.glob("*.png")))
    assert not await asyncio.to_thread(lambda: list(tmp_path.glob("document-read-*")))
    for result in (pdf, pdf_search):
        assert "document_images" not in result
        assert "image_input" not in result


class _LargeTextInspector(InspectFileTool):
    async def execute(
        self,
        arguments: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        result = await super().execute(arguments, context)
        result["content"] = "Long extraction " * 5000
        return result


@pytest.mark.asyncio
async def test_spooled_text_keeps_structure_warning_but_does_not_attach_images(
    tmp_path: Path,
) -> None:
    (tmp_path / "source.pdf").write_bytes(_pdf(1))
    executor = DefaultToolExecutor(
        ToolRegistry([_LargeTextInspector()]),
        result_store=LocalToolResultStore(tmp_path / ".my-agent" / "artifacts"),
    )
    text = await executor.execute(
        ToolCall(call_id="inspect", name="inspect_file", arguments={"path": "source.pdf"}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    text = (
        project_tool_result(
            ModelInputItem.tool_result(
                "document",
                "read_document" if "document_images" in json.loads(text) else "inspect_file",
                text,
            ),
            uuid4(),
            None,
        ).content
        or "{}"
    )
    result = decode_tool_result(text)
    assert result["delivery_status"] == "partial"
    assert result["structure_warning"] == STRUCTURE_LOSS_WARNING
    wire = OpenAIResponsesProvider._to_openai_item(
        ModelInputItem.tool_result("inspect", "inspect_file", text)
    )
    assert isinstance(wire["output"], str)
    assert "document_images" not in result
    assert not await asyncio.to_thread(lambda: list(tmp_path.glob("*.png")))
