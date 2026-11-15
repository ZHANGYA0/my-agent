"""Bounded document pages delivered as both layout text and source pixels."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from my_agent.domain.models import RiskLevel, ToolSideEffect, ToolSpec
from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.builtin.files import (
    InspectFileTool,
    read_bytes_bounded,
    resolve_workspace_path,
)
from my_agent.tools.builtin.pdf_pages import ViewPdfPageTool
from my_agent.tools.protocol import ToolExecutionContext

_OFFICE = frozenset({".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt", ".odt", ".ods", ".odp"})


class ReadDocumentTool:
    """Never substitute text-only output for a failed page render."""

    def __init__(self, office_sandbox: SandboxBackend | None = None) -> None:
        # Composition supplies a networkless sandbox only, never a host process backend.
        self._office_sandbox = office_sandbox

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="read_document",
            description=(
                "Explicitly VIEW selected document page images, with companion layout text. "
                "First use inspect_file/search for text screening, then call this tool only "
                "when you choose image verification for relevant PDF/Office pages. "
                "This is an image-viewing action, not the default text reader. "
                "start/limit are physical PDF pages, or converted PDF pages for Office (NOT "
                "paragraphs, sheet rows, or necessarily slides). Physical PDF pages include "
                "covers and may differ from printed body pagination; converted Office "
                "pagination may differ from the author's layout. Read at most 3 pages per call. "
                "Include table-header pages and footnotes; use next_start to continue. "
                "For dense details use view_image crops of rendered_path. Office conversion "
                "requires LibreOffice in the configured networkless sandbox; missing/failed "
                "rendering is an error, never a silent text-only fallback."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start": {"type": "integer", "minimum": 1, "default": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1},
                    "max_chars": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 40000,
                        "default": 6000,
                    },
                    "dpi": {"type": "integer", "minimum": 72, "maximum": 240, "default": 180},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "source_sha256": {"type": "string"},
                    "rendered_pdf_sha256": {"type": "string"},
                    "rendered_pdf_path": {"type": "string"},
                    "page_count": {"type": "integer"},
                    "start": {"type": "integer"},
                    "returned_pages": {"type": "integer"},
                    "next_start": {"type": ["integer", "null"]},
                    "content": {"type": "string"},
                    "text_truncated": {"type": "boolean"},
                    "document_images": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 3,
                        "items": {"type": "object"},
                    },
                    "visual_evidence": {"const": "images_ready_not_semantically_verified"},
                    "pagination_basis": {"type": "string"},
                    "renderer": {"type": "string"},
                },
                "required": [
                    "path",
                    "source_sha256",
                    "rendered_pdf_sha256",
                    "rendered_pdf_path",
                    "page_count",
                    "start",
                    "returned_pages",
                    "next_start",
                    "content",
                    "text_truncated",
                    "document_images",
                    "visual_evidence",
                    "pagination_basis",
                    "renderer",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R1_WORKSPACE_WRITE,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.WORKSPACE_WRITE,
            resource_scopes=["workspace:read", "workspace:write"],
            max_concurrency=1,
            timeout_seconds=90,
        )

    async def execute(
        self,
        arguments: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        requested = str(arguments["path"])
        source = resolve_workspace_path(context.workspace, requested)
        suffix = source.suffix.casefold()
        if suffix not in _OFFICE | {".pdf"}:
            raise ValueError("Expected PDF, Word, spreadsheet, or presentation document.")
        start = _bounded_int(arguments, "start", 1, 1, 100000)
        limit = _bounded_int(arguments, "limit", 1, 1, 3)
        max_chars = _bounded_int(arguments, "max_chars", 6000, 1, 40000)
        dpi = _bounded_int(arguments, "dpi", 180, 72, 240)
        raw = await asyncio.to_thread(
            read_bytes_bounded,
            source,
            InspectFileTool.MAX_PDF_SOURCE_BYTES,
            "Document exceeds 64 MiB limit.",
        )
        if suffix in {".docx", ".xlsx", ".pptx"}:
            InspectFileTool.validate_office_archive(raw)
        if suffix != ".pdf" and self._office_sandbox is None:
            raise RuntimeError(
                "Office visual verification requires LibreOffice in a networkless "
                "container or WSL Bubblewrap sandbox. No text-only fallback was used."
            )
        directory = Path(tempfile.mkdtemp(prefix="document-read-", dir=context.workspace))
        snapshot = directory / ("source" + suffix)
        await asyncio.to_thread(snapshot.write_bytes, raw)
        pdf_path = snapshot if suffix == ".pdf" else directory / "source.pdf"
        if suffix != ".pdf":
            await self._convert(snapshot, directory, context)
        pdf_raw = await asyncio.to_thread(
            read_bytes_bounded,
            pdf_path,
            InspectFileTool.MAX_PDF_SOURCE_BYTES,
            "Converted PDF exceeds 64 MiB limit.",
        )
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_raw))
        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported.")
        count = len(reader.pages)
        if start > count:
            raise ValueError(f"PDF has {count} pages; page {start} is out of range.")
        end = min(count, start + limit - 1)
        rendered: list[dict[str, Any]] = []
        texts: list[str] = []
        relative_pdf = pdf_path.relative_to(context.workspace).as_posix()
        for number in range(start, end + 1):
            page = await ViewPdfPageTool().execute(
                {"path": relative_pdf, "page": number, "dpi": dpi},
                context,
            )
            rendered.append(
                {
                    "page": number,
                    "rendered_path": page["rendered_path"],
                    "image_input": page["image_input"],
                }
            )
            source_page = reader.pages[number - 1]
            text = (
                source_page.extract_text(extraction_mode="layout") or ""
                if source_page.get_contents() is not None
                else ""
            )
            texts.append(f"Page {number}:\n{text}")
        content = "\n\n".join(texts)
        return {
            "path": requested,
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "rendered_pdf_sha256": hashlib.sha256(pdf_raw).hexdigest(),
            "rendered_pdf_path": relative_pdf,
            "page_count": count,
            "start": start,
            "returned_pages": end - start + 1,
            "next_start": end + 1 if end < count else None,
            "document_images": rendered,
            "visual_evidence": "images_ready_not_semantically_verified",
            "pagination_basis": (
                "physical_source_pdf_pages"
                if suffix == ".pdf"
                else "LibreOffice_converted_pdf_pages_not_original_Word_pagination"
            ),
            "renderer": "pypdfium2" if suffix == ".pdf" else "LibreOffice+pypdfium2",
            "content": content[:max_chars],
            "text_truncated": len(content) > max_chars,
        }

    async def _convert(
        self,
        source: Path,
        directory: Path,
        context: ToolExecutionContext,
    ) -> None:
        assert self._office_sandbox is not None
        profile = directory / "profile"
        (profile / "user").mkdir(parents=True)
        # Explicitly disable macros for the fresh, per-conversion profile.
        (profile / "user" / "registrymodifications.xcu").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
            '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
            '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
            "</item></oor:items>",
            encoding="utf-8",
        )
        result = await self._office_sandbox.execute(
            CommandRequest(
                executable="libreoffice",
                arguments=[
                    "--headless",
                    "--norestore",
                    "--nodefault",
                    "--nolockcheck",
                    "-env:UserInstallation=file://"
                    + quote(self._office_sandbox.workspace_path(profile)),
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    self._office_sandbox.workspace_path(directory),
                    self._office_sandbox.workspace_path(source),
                ],
                cwd=context.workspace,
                timeout_seconds=60,
                environment={"HOME": "/tmp", "SAL_USE_VCLPLUGIN": "svp"},
                workspace_access="write",
            )
        )
        diagnostics = directory / "render-diagnostics.json"
        diagnostics.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        if result.timed_out or result.exit_code != 0 or not (directory / "source.pdf").is_file():
            raise RuntimeError(
                "Office page rendering failed or LibreOffice is unavailable in the sandbox. "
                "Visual verification is incomplete; no text-only fallback was used. "
                "Diagnostics: " + json.dumps(diagnostics.relative_to(context.workspace).as_posix())
            )


def _bounded_int(arguments: dict[str, Any], name: str, default: int, low: int, high: int) -> int:
    value = arguments.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}.")
    return value
