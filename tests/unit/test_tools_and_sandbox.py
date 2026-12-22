from __future__ import annotations

import asyncio
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from docx import Document
from openpyxl import Workbook
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

from my_agent.artifacts.local import LocalArtifactStore
from my_agent.artifacts.models import StoredArtifact
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelInputItem,
    RiskLevel,
    SourceReference,
    ToolCall,
    ToolIdempotency,
    ToolRetryPolicy,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.sandbox.container import DockerContainerSandbox
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import CommandRequest
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.audio import TranscribeAudioTool
from my_agent.tools.builtin.command import (
    RunCommandTool,
    RunHighRiskCommandTool,
    _requires_high_risk_tool,
)
from my_agent.tools.builtin.files import InspectFileTool, ReadTextFileTool, WriteTextFileTool
from my_agent.tools.builtin.images import ViewImageTool
from my_agent.tools.builtin.results import ReadToolResultTool
from my_agent.tools.builtin.vision import AnalyzeImageTool
from my_agent.tools.builtin.workspace import SearchWorkspaceTextTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError, ToolOutputError
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


class _ContractTool:
    def __init__(
        self,
        *,
        result: Any = "ok",
        failures: int = 0,
        delay: float = 0,
        max_concurrency: int = 1,
        output_schema: dict[str, Any] | None = None,
        retry: ToolRetryPolicy | None = None,
        has_side_effects: bool = False,
        idempotency: ToolIdempotency = ToolIdempotency.NONE,
        max_result_bytes: int = 65_536,
    ) -> None:
        self.result = result
        self.failures = failures
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self._spec = ToolSpec(
            name="contract_tool",
            version="contract-v1",
            description="Exercise the complete tool contract.",
            input_schema={"type": "object", "additionalProperties": False},
            output_schema=output_schema or {},
            risk_level=RiskLevel.R0_READ_ONLY,
            has_side_effects=has_side_effects,
            idempotency=idempotency,
            timeout_seconds=0.02,
            max_concurrency=max_concurrency,
            retry=retry or ToolRetryPolicy(),
            max_result_bytes=max_result_bytes,
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> Any:
        del arguments, context
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.calls <= self.failures:
                raise OSError("temporary")
            return self.result
        finally:
            self.active -= 1


class _FailingArtifactStore(LocalArtifactStore):
    async def save_file(
        self,
        run_id,
        call_id,
        path,
        *,
        workspace,
    ) -> StoredArtifact:
        del run_id, call_id, path, workspace
        raise OSError("injected capture failure")


@pytest.mark.asyncio
async def test_file_tools_stay_inside_workspace(tmp_path: Path) -> None:
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    writer = WriteTextFileTool()
    reader = ReadTextFileTool()

    await writer.execute({"path": "notes/test.txt", "content": "hello"}, context)

    page = await reader.execute({"path": "notes/test.txt"}, context)
    assert page["content"] == "hello"
    assert page["source_file"] == {"path": "notes/test.txt", "total_lines": 1, "total_chars": 5}
    assert (
        page["range_in_source_file"]["start_line"] == page["range_in_source_file"]["end_line"] == 1
    )
    with pytest.raises(PermissionError):
        await reader.execute({"path": "../outside.txt"}, context)
    (tmp_path / ".env").write_text("TOKEN=secret", encoding="utf-8")
    with pytest.raises(PermissionError, match="Sensitive"):
        await reader.execute({"path": ".env"}, context)


@pytest.mark.asyncio
@pytest.mark.parametrize("range_arguments", [{}, {"start_line": 1, "line_count": 5}])
@pytest.mark.parametrize("raw", [b"%PDF-1.4\n\xe2\xe3\xcf\xd3\n", b"binary\x00data"])
async def test_raw_text_rejection_gives_document_recovery_without_lossy_decode(
    tmp_path: Path,
    range_arguments: dict[str, int],
    raw: bytes,
) -> None:
    source = tmp_path / "source.dat"
    source.write_bytes(raw)
    with pytest.raises(ValueError, match="inspect_file"):
        await ReadTextFileTool().execute(
            {"path": source.name, **range_arguments},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert source.read_bytes() == raw


@pytest.mark.asyncio
async def test_file_write_is_atomic_preserves_newlines_and_checks_approved_preimage(
    tmp_path: Path,
) -> None:
    target = tmp_path / "notes.txt"
    target.write_bytes(b"before\r\nline\r\n")
    before_sha256 = hashlib.sha256(target.read_bytes()).hexdigest()
    tool = WriteTextFileTool()
    context = ToolExecutionContext(
        run_id=uuid4(),
        workspace=tmp_path,
        preconditions={"target_sha256": before_sha256},
    )

    await tool.execute({"path": "notes.txt", "content": "after\nline\n"}, context)

    assert target.read_bytes() == b"after\r\nline\r\n"
    leftovers = await asyncio.to_thread(lambda: list(tmp_path.glob(".notes.txt.*")))
    assert not leftovers
    stale = ToolExecutionContext(
        run_id=uuid4(),
        workspace=tmp_path,
        preconditions={"target_sha256": before_sha256},
    )
    with pytest.raises(RuntimeError, match="changed after approval"):
        await tool.execute({"path": "notes.txt", "content": "stale"}, stale)


@pytest.mark.asyncio
async def test_inspect_file_parses_json_csv_markdown_and_pdf(tmp_path: Path) -> None:
    (tmp_path / "data.json").write_text('{"ready": true}', encoding="utf-8")
    (tmp_path / "sales.csv").write_text("item,amount\nalpha,12\nbeta,30\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("# Notes\nverified\n", encoding="utf-8")
    (tmp_path / "brief.pdf").write_bytes(_minimal_pdf("Phase 2 PDF evidence"))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = InspectFileTool()

    json_result = await tool.execute({"path": "data.json"}, context)
    csv_result = await tool.execute({"path": "sales.csv"}, context)
    markdown_result = await tool.execute({"path": "notes.md", "max_chars": 7}, context)
    pdf_result = await tool.execute({"path": "brief.pdf"}, context)

    assert json_result["metadata"] == {"root_type": "dict", "item_count": 1}
    assert csv_result["metadata"] == {
        "row_count": 3,
        "column_count": 2,
        "header": ["item", "amount"],
    }
    assert markdown_result["content"] == "# Notes"
    assert markdown_result["truncated"] is True
    assert pdf_result["metadata"] == {
        "page_count": 1,
        "page_count_basis": "physical_pdf_pages_including_front_matter",
        "start": 1,
        "returned_items": 1,
        "next_start": None,
        "extraction_mode": "plain",
        "next_char_offset": None,
    }
    assert "Phase 2 PDF evidence" in str(pdf_result["content"])
    assert pdf_result["visual_verification"]["required"] is True
    assert pdf_result["visual_verification"]["performed_by_this_tool"] is False
    assert "view_pdf_page" in pdf_result["visual_verification"]["next_action"]
    assert all(
        "visual_verification" not in result
        for result in (
            json_result,
            csv_result,
            markdown_result,
        )
    )
    # Keep the warning ahead of potentially long content in serialized previews.
    assert list(pdf_result).index("visual_verification") < list(pdf_result).index("content")
    assert all(
        result["validation"] == "parsed"
        for result in (json_result, csv_result, markdown_result, pdf_result)
    )

    layout_result = await tool.execute({"path": "brief.pdf", "preserve_layout": True}, context)
    assert "Phase 2 PDF evidence" in str(layout_result["content"])
    assert layout_result["metadata"]["extraction_mode"] == "layout"
    assert layout_result["visual_verification"]["performed_by_this_tool"] is False
    with pytest.raises(ValueError, match="only for PDF"):
        await tool.execute({"path": "notes.md", "preserve_layout": True}, context)

    metadata_writer = PdfWriter()
    metadata_writer.add_page(PdfReader(io.BytesIO(_minimal_pdf("Versioned"))).pages[0])
    metadata_writer.add_metadata({"/Title": "Adopted report", "/Author": "Example body"})
    with (tmp_path / "versioned.pdf").open("wb") as output:
        metadata_writer.write(output)
    versioned = await tool.execute({"path": "versioned.pdf"}, context)
    assert versioned["metadata"]["document_metadata"]["title"] == "Adopted report"
    assert versioned["metadata"]["document_metadata"]["author"] == "Example body"


@pytest.mark.asyncio
async def test_pdf_page_read_and_literal_search_continue_past_100_pages(tmp_path: Path) -> None:
    writer = PdfWriter()
    for _ in range(101):
        writer.add_blank_page(width=100, height=100)
    writer.add_page(PdfReader(io.BytesIO(_minimal_pdf("Late-page evidence"))).pages[0])
    writer.add_blank_page(width=100, height=100)
    with (tmp_path / "long.pdf").open("wb") as output:
        writer.write(output)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    page = await InspectFileTool().execute({"path": "long.pdf", "start": 102, "limit": 1}, context)
    assert "Page 102:" in page["content"]
    assert "Late-page evidence" in page["content"]
    assert page["metadata"]["page_count"] == 103
    assert page["metadata"]["next_start"] == 103
    with pytest.raises(ValueError, match="20 pages"):
        await InspectFileTool().execute({"path": "long.pdf", "limit": 21}, context)

    first = await SearchWorkspaceTextTool().execute(
        {"path": "long.pdf", "query": "Late-page", "max_pdf_pages_scanned": 50}, context
    )
    assert first["matches"] == []
    assert first["next_cursor"] == "51:0"
    assert first["pdf_coverage"]["scope"] == "extracted_text_only_no_ocr"
    assert first["pdf_coverage"]["path"] == "long.pdf"
    assert first["pdf_coverage"]["page_count"] == 103
    assert first["pdf_coverage"]["first_scanned_page"] == 1
    assert first["pdf_coverage"]["last_scanned_page"] == 50
    assert first["pdf_coverage"]["empty_text_pages"] == list(range(1, 51))
    assert "image/diagram text was not OCRed" in first["pdf_coverage"]["warning"]
    assert first["pdf_coverage"]["scope"] == "extracted_text_only_no_ocr"
    second = await SearchWorkspaceTextTool().execute(
        {
            "path": "long.pdf",
            "query": "Late-page",
            "max_pdf_pages_scanned": 100,
            "cursor": first["next_cursor"],
        },
        context,
    )
    assert second["matches"][0]["page"] == 102
    assert "Late-page evidence" in second["matches"][0]["preview"]
    assert second["pdf_coverage"]["first_scanned_page"] == 51
    assert second["pdf_coverage"]["last_scanned_page"] == 103
    assert 102 not in second["pdf_coverage"]["empty_text_pages"]
    assert second["pdf_coverage"]["text_capped_pages"] == []


@pytest.mark.asyncio
async def test_pdf_search_reports_text_cap_without_claiming_visual_absence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import jsonschema

    (tmp_path / "poster.pdf").write_bytes(b"mocked PDF reader input")
    reader = SimpleNamespace(
        is_encrypted=False,
        pages=[
            SimpleNamespace(extract_text=lambda: "x" * 1_000_001 + "beyond-cap"),
        ],
    )
    monkeypatch.setattr("pypdf.PdfReader", lambda _: reader)
    tool = SearchWorkspaceTextTool()
    result = await tool.execute(
        {"path": "poster.pdf", "query": "beyond-cap"},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert result["matches"] == []
    assert result["truncated"] is False  # No further pages; text cap is a separate limit.
    assert result["pdf_coverage"]["text_capped_pages"] == [1]
    assert result["pdf_coverage"]["scope"] == "extracted_text_only_no_ocr"
    jsonschema.validate(result, tool.spec.output_schema)


@pytest.mark.asyncio
async def test_pdf_physical_count_does_not_guess_printed_body_pagination(tmp_path: Path) -> None:
    writer = PdfWriter()
    for text in ("Exhibition catalogue cover", "Gallery inventory - p.1"):
        writer.add_page(PdfReader(io.BytesIO(_minimal_pdf(text))).pages[0])
    with (tmp_path / "catalogue.pdf").open("wb") as output:
        writer.write(output)
    tool = InspectFileTool()
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    cover = await tool.execute({"path": "catalogue.pdf", "start": 1, "limit": 1}, context)
    body = await tool.execute({"path": "catalogue.pdf", "start": 2, "limit": 1}, context)
    assert cover["metadata"]["page_count"] == 2
    assert cover["metadata"]["page_count_basis"] == "physical_pdf_pages_including_front_matter"
    assert "Gallery inventory - p.1" in body["content"]
    assert "body_page_count" not in cover["metadata"]


@pytest.mark.asyncio
async def test_pdf_tools_page_large_sources_without_expanding_output(tmp_path: Path) -> None:
    writer = PdfWriter()
    writer.add_page(PdfReader(io.BytesIO(_minimal_pdf("Large PDF evidence"))).pages[0])
    writer.add_attachment("padding.bin", b"x" * (10 * 1024 * 1024))
    with (tmp_path / "large.pdf").open("wb") as output:
        writer.write(output)
    assert (tmp_path / "large.pdf").stat().st_size > 10 * 1024 * 1024
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    inspected = await InspectFileTool().execute(
        {"path": "large.pdf", "start": 1, "limit": 1, "max_chars": 1_000}, context
    )
    searched = await SearchWorkspaceTextTool().execute(
        {"path": "large.pdf", "query": "Large PDF evidence"}, context
    )

    assert "Large PDF evidence" in inspected["content"]
    assert inspected["total_bytes"] > 10 * 1024 * 1024
    assert searched["matches"][0]["page"] == 1


@pytest.mark.asyncio
async def test_inspect_file_rejects_invalid_or_unsupported_content(tmp_path: Path) -> None:
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    (tmp_path / "bad.csv").write_text("a,b\n1\n", encoding="utf-8")
    (tmp_path / "image.png").write_bytes(b"not-an-image")
    (tmp_path / "real-binary.png").write_bytes(b"\x89PNG\r\n\x1a\n\xff")
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-1.4\nnot-a-valid-pdf")
    encrypted = PdfWriter()
    encrypted.add_blank_page(width=100, height=100)
    encrypted.encrypt("secret")
    encrypted_bytes = io.BytesIO()
    encrypted.write(encrypted_bytes)
    (tmp_path / "encrypted.pdf").write_bytes(encrypted_bytes.getvalue())
    (tmp_path / "too-large.txt").write_bytes(b"x" * (10 * 1024 * 1024 + 1))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = InspectFileTool()

    with pytest.raises(json.JSONDecodeError):
        await tool.execute({"path": "bad.json"}, context)
    with pytest.raises(ValueError, match="inconsistent"):
        await tool.execute({"path": "bad.csv"}, context)
    with pytest.raises(ValueError, match="Unsupported"):
        await tool.execute({"path": "image.png"}, context)
    with pytest.raises(ValueError, match="Unsupported"):
        await tool.execute({"path": "real-binary.png"}, context)
    with pytest.raises(PdfReadError, match=r"EOF marker|Stream has ended"):
        await tool.execute({"path": "bad.pdf"}, context)
    with pytest.raises(ValueError, match="Encrypted"):
        await tool.execute({"path": "encrypted.pdf"}, context)
    with pytest.raises(ValueError, match="10 MiB"):
        await tool.execute({"path": "too-large.txt"}, context)


@pytest.mark.asyncio
async def test_inspect_file_pages_office_documents(tmp_path: Path) -> None:
    document = Document()
    document.add_paragraph("First paragraph")
    document.add_paragraph("Second paragraph")
    document.save(tmp_path / "notes.docx")

    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["item", "amount"])
    sheet.append(["alpha", 12])
    sheet.append(["beta", 30])
    workbook.save(tmp_path / "sales.xlsx")

    presentation = Presentation()
    first = presentation.slides.add_slide(presentation.slide_layouts[5])
    first.shapes.title.text = "Introduction"
    second = presentation.slides.add_slide(presentation.slide_layouts[5])
    second.shapes.title.text = "Conclusion"
    presentation.save(tmp_path / "brief.pptx")

    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = InspectFileTool()
    docx_result = await tool.execute({"path": "notes.docx", "start": 2, "limit": 1}, context)
    xlsx_result = await tool.execute(
        {"path": "sales.xlsx", "section": "Sales", "start": 2, "limit": 1}, context
    )
    pptx_result = await tool.execute({"path": "brief.pptx", "start": 2, "limit": 1}, context)

    assert docx_result["file_type"] == "docx"
    assert docx_result["content"] == "2: Second paragraph"
    assert xlsx_result["file_type"] == "xlsx"
    assert xlsx_result["content"] == "2: alpha | 12"
    assert xlsx_result["metadata"]["worksheets"] == ["Sales"]
    assert xlsx_result["metadata"]["next_start"] == 3
    assert pptx_result["file_type"] == "pptx"
    assert "Conclusion" in pptx_result["content"]
    assert pptx_result["metadata"]["slide_count"] == 2
    for result in (docx_result, xlsx_result, pptx_result):
        assert result["visual_verification"]["required"] is True
        assert result["visual_verification"]["performed_by_this_tool"] is False
        assert "does not render Office documents" in result["visual_verification"]["next_action"]
        assert result["validation"] == "parsed"

    first_chunk = await tool.execute(
        {"path": "sales.xlsx", "start": 2, "limit": 1, "max_chars": 5}, context
    )
    second_chunk = await tool.execute(
        {
            "path": "sales.xlsx",
            "start": 2,
            "limit": 1,
            "max_chars": 40,
            "char_offset": first_chunk["metadata"]["next_char_offset"],
        },
        context,
    )
    assert first_chunk["content"] + second_chunk["content"] == "2: alpha | 12"
    assert first_chunk["metadata"]["next_start"] == 2


@pytest.mark.asyncio
async def test_inspect_file_reads_colored_blank_xlsx_cells_with_coordinates(tmp_path: Path) -> None:
    from openpyxl.styles import PatternFill

    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Map"
    sheet["A1"] = "START"
    sheet["B1"].fill = PatternFill(fill_type="solid", fgColor="FF00FF00")
    sheet["C2"] = "END"
    sheet["C2"].fill = PatternFill(fill_type="solid", fgColor="FF4A86E8")
    workbook.save(tmp_path / "map.xlsx")

    tool = InspectFileTool()
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    first = await tool.execute(
        {"path": "map.xlsx", "include_styles": True, "start": 1, "limit": 1}, context
    )
    second = await tool.execute(
        {"path": "map.xlsx", "include_styles": True, "start": 2, "limit": 1}, context
    )

    assert first["content"] == "1: A1=START | B1=<empty> [fill=#00FF00]"
    assert first["metadata"]["next_start"] == 2
    assert second["content"] == "2: C2=END [fill=#4A86E8]"
    assert second["metadata"]["next_start"] is None
    (tmp_path / "plain.txt").write_text("plain", encoding="utf-8")
    with pytest.raises(ValueError, match="only for XLSX"):
        await tool.execute({"path": "plain.txt", "include_styles": True}, context)


@pytest.mark.asyncio
async def test_view_image_returns_verified_reference_without_inline_pixels(tmp_path: Path) -> None:
    target = tmp_path / "board.png"
    Image.new("RGB", (8, 8), "white").save(target)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    result = await ViewImageTool().execute({"path": "board.png"}, context)

    assert result["image_input"]["media_type"] == "image/png"
    assert result["image_input"]["width"] == 8
    assert result["image_input"]["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert "base64" not in json.dumps(result)

    with pytest.raises(PermissionError, match="escapes workspace"):
        await ViewImageTool().execute({"path": "../board.png"}, context)

    outcome = await DefaultToolExecutor(ToolRegistry([ViewImageTool()])).execute_with_artifacts(
        ToolCall(call_id="image-call", name="view_image", arguments={"path": "board.png"}),
        context,
    )
    assert "image_input" in decode_tool_result(outcome.output)
    image_item = ModelInputItem.tool_result("image-call", "view_image", outcome.output)
    estimator = HeuristicTokenEstimator()
    assert estimator.estimate_items([image_item]) == (
        estimator.estimate_items([image_item], include_media=False) + 8_192
    )

    crop = await ViewImageTool().execute(
        {"path": "board.png", "region": {"x": 2, "y": 3, "width": 4, "height": 5}},
        context,
    )
    assert crop["image_input"]["region"] == {"x": 2, "y": 3, "width": 4, "height": 5}
    with pytest.raises(ValueError, match="bounds"):
        await ViewImageTool().execute(
            {"path": "board.png", "region": {"x": 7, "y": 0, "width": 2, "height": 1}},
            context,
        )


@pytest.mark.asyncio
async def test_transcribe_audio_uses_separate_model_and_returns_only_final_text(
    tmp_path: Path,
) -> None:
    audio = tmp_path / "speech.mp3"
    audio.write_bytes(b"ID3" + b"\x00" * 20)
    calls: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(
            status="completed",
            output=[
                SimpleNamespace(type="reasoning", summary=["hidden"]),
                SimpleNamespace(
                    type="message",
                    content=[SimpleNamespace(type="output_text", text="spoken words")],
                ),
            ],
        )

    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = TranscribeAudioTool("test-key", client=client)
    result = await tool.execute({"path": "speech.mp3"}, context)

    assert result["model"] == "doubao-seed-2.0-mini"
    assert result["transcript"] == "spoken words"
    assert calls[0]["input"][0]["content"][1]["type"] == "input_audio"
    assert "hidden" not in json.dumps(result)
    with pytest.raises(ValueError, match="Unsupported audio format"):
        await tool.execute({"path": "speech.txt"}, context)


@pytest.mark.asyncio
async def test_analyze_image_sends_validated_image_and_only_returns_observations(
    tmp_path: Path,
) -> None:
    image_path = tmp_path / "diagram.png"
    Image.new("RGB", (12, 8), "white").save(image_path)
    calls: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(
            status="completed",
            output=[
                SimpleNamespace(type="reasoning", summary=["hidden"]),
                SimpleNamespace(
                    type="message",
                    content=[SimpleNamespace(type="output_text", text="A square on the left.")],
                ),
            ],
        )

    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = AnalyzeImageTool("test-key", client=client)
    result = await tool.execute(
        {"path": "diagram.png", "question": "Describe the visible shapes."}, context
    )

    assert tool.spec.risk_level == RiskLevel.R2_EXTERNAL_OR_COMMAND
    assert tool.spec.side_effect_type == ToolSideEffect.NETWORK_READ
    assert result["model"] == "doubao-seed-2.1-pro"
    assert result["observations"] == "A square on the left."
    assert result["sha256"] == hashlib.sha256(image_path.read_bytes()).hexdigest()
    assert calls[0]["input"][0]["content"][1]["type"] == "input_image"
    assert calls[0]["input"][0]["content"][1]["image_url"].startswith("data:image/png;base64,")
    assert "hidden" not in json.dumps(result)
    with pytest.raises(ValueError, match="1000 characters"):
        await tool.execute({"path": "diagram.png", "question": "x" * 1_001}, context)
    with pytest.raises(ValueError, match="Unsupported image format"):
        Image.new("RGB", (12, 8), "white").save(tmp_path / "wrong.gif")
        await tool.execute({"path": "wrong.gif", "question": "What?"}, context)


@pytest.mark.asyncio
async def test_artifact_capture_failure_does_not_retry_successful_file_write(
    tmp_path: Path,
) -> None:
    registry = ToolRegistry([WriteTextFileTool()])
    executor = DefaultToolExecutor(
        registry,
        artifact_store=_FailingArtifactStore(tmp_path / "artifacts"),
    )

    outcome = await executor.execute_with_artifacts(
        ToolCall(
            call_id="write-once",
            name="write_text_file",
            arguments={"path": "once.txt", "content": "written once"},
        ),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert decode_tool_result(outcome.output)["characters_written"] == len("written once")
    assert (tmp_path / "once.txt").read_text(encoding="utf-8") == "written once"
    assert outcome.artifacts == []
    assert outcome.artifact_capture_error_types == ["OSError"]


@pytest.mark.asyncio
async def test_source_projection_failure_does_not_fail_completed_tool_call(
    tmp_path: Path,
) -> None:
    class SourceProjectionFailureTool:
        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="source_projection_failure",
                description="Return valid data but fail while projecting optional sources.",
                input_schema={"type": "object", "additionalProperties": False},
                output_schema={
                    "type": "object",
                    "properties": {"value": {"type": "string"}},
                    "required": ["value"],
                    "additionalProperties": False,
                },
            )

        async def execute(
            self, arguments: dict[str, Any], context: ToolExecutionContext
        ) -> dict[str, str]:
            del arguments, context
            return {"value": "completed"}

        def source_references(self, result: Any) -> list[SourceReference]:
            del result
            raise ValueError("invalid source metadata")

    registry = ToolRegistry([SourceProjectionFailureTool()])
    outcome = await DefaultToolExecutor(registry).execute_with_artifacts(
        ToolCall(call_id="source-1", name="source_projection_failure", arguments={}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert decode_tool_result(outcome.output) == {"value": "completed"}
    assert outcome.sources == []
    assert outcome.source_capture_error_types == ["ValueError"]


@pytest.mark.asyncio
async def test_local_sandbox_rejects_external_cwd(tmp_path: Path) -> None:
    sandbox = LocalProcessSandbox(tmp_path)
    with pytest.raises(PermissionError):
        await sandbox.execute(
            CommandRequest(executable="python", arguments=["--version"], cwd=tmp_path.parent)
        )


@pytest.mark.asyncio
async def test_high_impact_commands_require_dedicated_r3_contract(tmp_path: Path) -> None:
    sandbox = LocalProcessSandbox(tmp_path)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    with pytest.raises(PermissionError, match="run_high_risk_command"):
        await RunCommandTool(sandbox).execute({"executable": "git", "arguments": ["push"]}, context)
    with pytest.raises(PermissionError, match="run_high_risk_command"):
        await RunCommandTool(sandbox).execute(
            {"executable": "git", "arguments": ["-C", ".", "push"]}, context
        )
    assert _requires_high_risk_tool("git", ["-c", "core.fsmonitor=false", "push"])
    assert _requires_high_risk_tool("uv", ["run", "pip", "install", "package"])
    assert _requires_high_risk_tool("python", ["-m", "pip", "install", "package"])
    assert _requires_high_risk_tool("pwsh", ["-Command", "Remove-Item target"])
    assert not _requires_high_risk_tool("git", ["-C", ".", "diff"])
    assert not _requires_high_risk_tool("python", ["-c", "print('ok')"])
    assert RunHighRiskCommandTool(sandbox).spec.risk_level == RiskLevel.R3_DESTRUCTIVE


@pytest.mark.asyncio
async def test_container_sandbox_applies_isolation_and_mounts_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[tuple[Any, ...]] = []
    stdin_values: list[bytes | None] = []

    class FakeProcess:
        returncode = 0

        async def communicate(self, value: bytes | None = None) -> tuple[bytes, bytes]:
            stdin_values.append(value)
            return b"ok", b""

    async def fake_subprocess(*arguments: Any, **kwargs: Any) -> FakeProcess:
        del kwargs
        commands.append(arguments)
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)
    sandbox = DockerContainerSandbox(tmp_path, docker_executable="docker-test")

    result = await sandbox.execute(
        CommandRequest(
            executable="python",
            arguments=["-c", "print('ok')"],
            cwd=tmp_path,
            environment={"CASE_ID": "sandbox-contract"},
            stdin="request-body",
        )
    )

    command = commands[0]
    assert result.stdout == "ok"
    assert stdin_values == [b"request-body"]
    assert "-i" in command
    assert command[:2] == ("docker-test", "run")
    assert ("--network", "none") == command[command.index("--network") :][:2]
    assert "--read-only" in command
    assert command[command.index("--user") + 1] == "65532:65532"
    assert "no-new-privileges:true" in command
    assert "ALL" in command
    mount = str(command[command.index("--mount") + 1])
    assert f"source={tmp_path}" in mount
    assert "target=/workspace" in mount
    assert "readonly" not in mount
    assert command[-4:] == ("python:3.13-alpine", "python", "-c", "print('ok')")


@pytest.mark.asyncio
async def test_container_read_access_mounts_workspace_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[tuple[object, ...]] = []

    class FakeProcess:
        returncode = 0

        async def communicate(self, value: bytes | None = None) -> tuple[bytes, bytes]:
            del value
            return b"ok", b""

    async def fake_subprocess(*arguments: object, **kwargs: object) -> FakeProcess:
        del kwargs
        commands.append(arguments)
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)
    sandbox = DockerContainerSandbox(tmp_path, docker_executable="docker-test")
    await sandbox.execute(
        CommandRequest(
            executable="python",
            cwd=tmp_path,
            workspace_access="read",
        )
    )
    command = commands[0]
    mount = str(command[command.index("--mount") + 1])
    assert mount.endswith(",readonly")


def test_container_sandbox_rejects_non_allowlisted_network(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not allowlisted"):
        DockerContainerSandbox(tmp_path, network="bridge")


@pytest.mark.asyncio
async def test_executor_validates_output_timeout_retry_and_concurrency(tmp_path: Path) -> None:
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    retrying = _ContractTool(
        failures=1,
        retry=ToolRetryPolicy(max_attempts=2),
        max_concurrency=1,
        output_schema={"type": "string"},
    )
    executor = DefaultToolExecutor(ToolRegistry([retrying]))
    call = ToolCall(call_id="retry", name="contract_tool")

    results = await asyncio.gather(
        executor.execute(call.model_copy(update={"call_id": "one"}), context),
        executor.execute(call.model_copy(update={"call_id": "two"}), context),
    )

    assert results == ["ok", "ok"]
    assert retrying.calls == 3
    assert retrying.max_active == 1

    invalid = _ContractTool(result={"wrong": True}, output_schema={"type": "string"})
    with pytest.raises(ToolOutputError, match="Invalid output"):
        await DefaultToolExecutor(ToolRegistry([invalid])).execute(call, context)

    slow = _ContractTool(delay=0.1)
    with pytest.raises(ToolExecutionError, match="TimeoutError") as raised:
        await DefaultToolExecutor(ToolRegistry([slow])).execute(call, context)
    assert raised.value.error_type == "TimeoutError"
    assert raised.value.public_summary.startswith("The tool exceeded its execution timeout.")
    assert "Side effects may already have occurred" in raised.value.public_summary


def test_registry_rejects_retry_for_non_idempotent_side_effect() -> None:
    unsafe = _ContractTool(
        retry=ToolRetryPolicy(max_attempts=2),
        has_side_effects=True,
    )

    with pytest.raises(ValueError, match="cannot retry"):
        ToolRegistry([unsafe])


def test_explicit_side_effect_type_enables_conservative_execution_flags() -> None:
    spec = ToolSpec(
        name="network",
        description="Network read.",
        input_schema={"type": "object"},
        side_effect_type=ToolSideEffect.NETWORK_READ,
    )

    assert spec.has_side_effects is True


def _minimal_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    content = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(content))
        content.extend(f"{number} 0 obj\n".encode())
        content.extend(body)
        content.extend(b"\nendobj\n")
    xref = len(content)
    content.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    content.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        content.extend(f"{offset:010d} 00000 n \n".encode())
    content.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(content)


@pytest.mark.asyncio
async def test_large_result_is_immutable_and_readable_only_by_own_run(tmp_path: Path) -> None:
    run_id = uuid4()
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)
    content = "start-" + ("x" * 2_000) + "-end"
    tool = _ContractTool(
        result=content,
        output_schema={"type": "string"},
        max_result_bytes=1_024,
    )
    result_store = LocalToolResultStore(tmp_path / "results")
    executor = DefaultToolExecutor(ToolRegistry([tool]), result_store=result_store)

    outcome = await executor.execute_with_artifacts(
        ToolCall(call_id="large", name="contract_tool"), context
    )
    assert outcome.output == content
    envelope = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result("large", "contract_tool", outcome.output), run_id, tool.spec
        ).content
        or "{}"
    )
    assert envelope["delivery_status"] == "partial"
    assert envelope["next_cursor"] is not None
    assert "tail_preview" not in envelope
    assert envelope["result_ref"] == f"tool-event://{run_id}/large"
    assert len(outcome.artifacts) == 1

    events = InMemoryEventStore()
    await events.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "inspect", "model": "test", "instructions": "safe"},
    )
    await events.append(
        run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": {"call_id": "large", "name": "contract_tool", "arguments": {}},
            "output": outcome.output,
            "artifact_ids": [artifact.artifact_id for artifact in outcome.artifacts],
            "output_format": "complete-v1",
        },
    )
    reader = ReadToolResultTool(result_store, events)
    chunk = await reader.execute(
        {
            "ref": envelope["result_ref"],
            "offset_bytes": len(content.encode()) - 8,
            "limit_bytes": 8,
        },
        context,
    )
    assert chunk["content"].endswith("-end")
    assert chunk["has_more"] is False
    with pytest.raises(PermissionError):
        await reader.execute(
            {"ref": envelope["result_ref"]},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
