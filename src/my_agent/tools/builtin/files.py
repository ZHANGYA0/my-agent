"""严格限制在 workspace 内的 UTF-8 文本文件工具."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import mimetypes
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Any, cast

from my_agent.artifacts.models import ArtifactLineage
from my_agent.domain.context_recovery import saved_fields
from my_agent.domain.models import (
    RiskLevel,
    ToolIdempotency,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.failures import PublicToolValueError, ToolFailureCode
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.result_paging import (
    ResultFits,
    file_line_count,
    fit_prefix,
    result_fits,
)

STRUCTURE_LOSS_WARNING = (
    "Text extraction may distort tables, columns, merged cells, equations, fractions, "
    "superscripts, subscripts, reading order, and "
    "label/value relationships. Use this text for search and initial screening. "
    "If a conclusion depends on structure, actively inspect the relevant original "
    "page images and verify headers, rows/columns, dates, units, formulas, and footnotes. "
    "If text conflicts with the source-page image, use the image; an Office-converted "
    "page may itself differ from the author's layout. Choose the needed pages or "
    "regions yourself. No images are attached by this text tool."
)


def resolve_workspace_path(workspace: Path, requested: str) -> Path:
    """解析路径并阻止 `..`、绝对路径等方式逃逸 workspace."""

    root = workspace.resolve()
    target = (root / requested).resolve()
    # 必须在 resolve 后判断, 否则 `folder/../../outside` 可以绕过字符串前缀检查.
    if not target.is_relative_to(root):
        raise PermissionError(f"Path escapes workspace: {requested}")
    _reject_sensitive_path(root, target)
    return target


def is_sensitive_workspace_path(root: Path, target: Path) -> bool:
    """判断路径是否属于默认禁止发送给模型或工具的本地敏感区域。"""

    relative = target.relative_to(root)
    parts = [part.casefold() for part in relative.parts]
    if any(part in {".git", ".my-agent", ".ssh", ".gnupg"} for part in parts):
        return True
    name = target.name.casefold()
    safe_env_templates = {".env.example", ".env.sample", ".env.template"}
    if (name == ".env" or name.startswith(".env.")) and name not in safe_env_templates:
        return True
    return name in {"credentials.json", "id_rsa", "id_ed25519"} or (
        target.suffix.casefold() in {".key", ".p12", ".pfx", ".pem"}
    )


def _reject_sensitive_path(root: Path, target: Path) -> None:
    """阻止模型工具读取或改写常见凭据和 Agent 自身状态。"""

    relative = target.relative_to(root)
    if is_sensitive_workspace_path(root, target):
        raise PermissionError(f"Sensitive workspace path is not available to tools: {relative}")


def read_bytes_bounded(target: Path, limit: int, error_message: str) -> bytes:
    with target.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(error_message)
    return raw


class ReadTextFileTool:
    """R0 只读文件工具."""

    _RANGE_BYTES = 65_536

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="read_text_file",
            description=(
                "Read UTF-8 verbatim. start_line (1-based) or line_count (default 100, max 200) "
                "adds numbering. total_chars counts file text, returned_chars includes numbering. "
                "Resume at range_in_source_file.next_start_line. "
                "Empty with has_more means an oversized line. "
                "Use inspect_file for PDF, Office or JSON/CSV validation."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer", "minimum": 1},
                    "line_count": {"type": "integer", "minimum": 1, "maximum": 200},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "source_file": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "total_lines": {"type": "integer"},
                            "total_chars": {"type": "integer", "minimum": 0},
                        },
                        "required": ["path", "total_lines", "total_chars"],
                        "additionalProperties": False,
                    },
                    "range_in_source_file": {
                        "type": "object",
                        "properties": {
                            "start_line": {"type": ["integer", "null"]},
                            "end_line": {"type": ["integer", "null"]},
                            "has_more": {"type": "boolean"},
                            "next_start_line": {"type": ["integer", "null"]},
                            "returned_chars": {"type": "integer", "minimum": 0},
                        },
                        "required": [
                            "start_line",
                            "end_line",
                            "has_more",
                            "next_start_line",
                            "returned_chars",
                        ],
                        "additionalProperties": False,
                    },
                    "saved_result": {"type": "object"},
                    "range_in_saved_result": {"type": "object"},
                    "content": {"type": "string"},
                },
                "required": ["source_file", "range_in_source_file", "content"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read"],
            max_concurrency=8,
        )

    async def execute(
        self,
        arguments: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(self._execute_sync, arguments, context)
        except UnicodeDecodeError:
            raise PublicToolValueError(ToolFailureCode.INVALID_TEXT_ENCODING) from None

    def _execute_sync(
        self,
        arguments: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        path = str(arguments["path"])
        target = resolve_workspace_path(context.workspace, path)
        if "start_line" in arguments or "line_count" in arguments:
            return self._read_range(
                target,
                path,
                int(arguments.get("start_line", 1)),
                int(arguments.get("line_count", 100)),
                context.result_output_fits or result_fits("read_text_file"),
                context.result_ref,
            )
        raw = read_bytes_bounded(
            target, 1_000_000, "Raw text reads are limited to 1,000,000 bytes."
        )
        if b"\x00" in raw:
            raise PublicToolValueError(ToolFailureCode.BINARY_TEXT_READ)
        content = raw.decode("utf-8-sig")
        total = file_line_count(content)
        return self._result(
            path, content, total, 1, total, total_chars=len(content), ref=context.result_ref
        )

    @staticmethod
    def _result(
        path: str,
        content: str,
        total: int,
        start: int,
        count: int,
        *,
        total_chars: int,
        ref: str | None,
    ) -> dict[str, Any]:
        more = start + count <= total
        return {
            "source_file": {"path": path, "total_lines": total, "total_chars": total_chars},
            "range_in_source_file": {
                "start_line": start if count else None,
                "end_line": start + count - 1 if count else None,
                "returned_chars": len(content),
                "has_more": more,
                "next_start_line": start + count if more and count else None,
            },
            **(saved_fields(ref, count, len(content)) if ref else {}),
            "content": content,
        }

    def _read_range(
        self,
        target: Path,
        path: str,
        start: int,
        limit: int,
        fits: ResultFits,
        ref: str | None,
    ) -> dict[str, Any]:
        lines: list[str] = []
        size = 0
        total = 0
        total_chars = 0
        # Retain original line endings for the file count, but keep the numbered
        # output's historical LF normalization. Scan even oversized lines in chunks.
        with target.open("r", encoding="utf-8-sig", newline="") as handle:
            in_line = False
            previous_cr = False
            while line := handle.readline(self._RANGE_BYTES + 1):
                total_chars += len(line)
                if "\x00" in line:
                    raise PublicToolValueError(ToolFailureCode.BINARY_TEXT_READ)
                # A size-limited readline can split CRLF between two chunks.
                continuation = in_line or (previous_cr and line == "\n")
                previous_cr = line.endswith("\r")
                in_line = not line.endswith(("\r", "\n"))
                if continuation:
                    continue
                total += 1
                if total >= start and len(lines) < limit and size <= self._RANGE_BYTES:
                    line = line.replace("\r\n", "\n").replace("\r", "\n")
                    numbered = f"{total}: {line}"
                    size += len(numbered.encode("utf-8"))
                    if size <= self._RANGE_BYTES:
                        lines.append(numbered)

        def build(count: int) -> dict[str, Any]:
            return self._result(
                path,
                "".join(lines[:count]),
                total,
                start,
                count,
                total_chars=total_chars,
                ref=ref,
            )

        # Budget the header and numbered body together. Never advance past a
        # line the model did not receive or offer a cursor that cannot progress.
        return build(fit_prefix(len(lines), build, fits))


class InspectFileTool:
    """对常见任务文件做受限、真实的内容解析。"""

    _MAX_SOURCE_BYTES = 10 * 1024 * 1024
    MAX_PDF_SOURCE_BYTES = 64 * 1024 * 1024
    _MAX_PDF_PAGES_PER_CALL = 20
    _OFFICE_SUFFIXES = frozenset({".docx", ".xlsx", ".pptx"})
    _TEXT_SUFFIXES = frozenset({".txt", ".log", ".md", ".markdown", ".json", ".jsonld", ".csv"})

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="inspect_file",
            description=(
                "Parse UTF-8 text, Markdown, JSON/JSON-LD, CSV, PDF, DOCX, XLSX, or PPTX inside "
                "the workspace. PDF start/limit select pages (at most 20 per call); "
                "PDF page_count and start use physical pages including covers, not printed "
                "body pagination. "
                "Office start/limit select paragraphs, spreadsheet rows, or slides, not "
                "rendered page numbers; converted Office pagination can differ from the "
                "author's layout. "
                "section selects an XLSX sheet; include_styles=true shows XLSX cell "
                "coordinates and fill colors, including colored blank cells; "
                "char_offset resumes long PDF/Office pages. PPTX extracts "
                "slide text frames and "
                "tables, not embedded pictures. For PDF tables or columns, set "
                "preserve_layout=true so extracted text keeps approximate horizontal layout. "
                "Text-only extraction for initial screening; tables/columns and mathematical "
                "typesetting (fractions, superscripts/subscripts) may lose structure. "
                "For structure-dependent conclusions, actively choose relevant page images "
                "with read_document or view_pdf_page to verify labels and values. "
                "This tool never attaches images or forces another tool call. "
                "Office needs a renderer or source-page images. "
                "If unavailable, report incomplete verification rather than silently using "
                "text alone. validation=parsed means parsing succeeded, not verified content."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "max_chars": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 40_000,
                        "default": 20_000,
                    },
                    "section": {"type": "string"},
                    "start": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                    "char_offset": {"type": "integer", "minimum": 0},
                    "include_styles": {"type": "boolean"},
                    "preserve_layout": {"type": "boolean"},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "file_type": {
                        "enum": ["text", "markdown", "json", "csv", "pdf", "docx", "xlsx", "pptx"]
                    },
                    "visual_verification": {
                        "type": "object",
                        "properties": {
                            "required": {"const": True},
                            "scope": {"const": "structure_dependent_conclusions"},
                            "performed_by_this_tool": {"const": False},
                            "next_action": {"type": "string"},
                        },
                        "required": ["required", "scope", "performed_by_this_tool", "next_action"],
                        "additionalProperties": False,
                    },
                    "structure_warning": {"type": "string"},
                    "media_type": {"type": "string"},
                    "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    "total_bytes": {"type": "integer", "minimum": 0},
                    "content": {"type": "string"},
                    "truncated": {"type": "boolean"},
                    "validation": {"const": "parsed"},
                    "metadata": {"type": "object"},
                },
                "required": [
                    "path",
                    "file_type",
                    "media_type",
                    "sha256",
                    "total_bytes",
                    "content",
                    "truncated",
                    "validation",
                    "metadata",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read"],
            max_concurrency=4,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(self._execute_sync, arguments, context)
        except UnicodeDecodeError:
            raise PublicToolValueError(ToolFailureCode.INVALID_TEXT_ENCODING) from None

    def _execute_sync(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        requested = str(arguments["path"])
        target = resolve_workspace_path(context.workspace, requested)
        suffix = target.suffix.casefold()
        if suffix not in self._TEXT_SUFFIXES | self._OFFICE_SUFFIXES | {".pdf"}:
            raise PublicToolValueError(ToolFailureCode.UNSUPPORTED_FILE_FORMAT)
        source_limit = self.MAX_PDF_SOURCE_BYTES if suffix == ".pdf" else self._MAX_SOURCE_BYTES
        limit_message = (
            "PDF inspection is limited to 64 MiB source files."
            if suffix == ".pdf"
            else "File inspection is limited to 10 MiB source files."
        )
        raw = read_bytes_bounded(target, source_limit, limit_message)
        max_chars = int(arguments.get("max_chars", 20_000))
        start = int(arguments.get("start", 1))
        limit = int(arguments.get("limit", 100))
        char_offset = int(arguments.get("char_offset", 0))
        section = arguments.get("section")
        include_styles = bool(arguments.get("include_styles", False))
        preserve_layout = bool(arguments.get("preserve_layout", False))
        if include_styles and suffix != ".xlsx":
            raise ValueError("include_styles is available only for XLSX files.")
        if preserve_layout and suffix != ".pdf":
            raise ValueError("preserve_layout is available only for PDF files.")
        if suffix not in self._OFFICE_SUFFIXES | {".pdf"} and (
            section is not None
            or "start" in arguments
            or "limit" in arguments
            or "char_offset" in arguments
        ):
            raise ValueError(
                "section/start/limit/char_offset are available only for PDF/Office files."
            )
        if section is not None and suffix != ".xlsx":
            raise ValueError("section selects an XLSX worksheet only.")
        metadata: dict[str, Any] = {}
        file_type = "text"
        media_type = "text/plain"
        page_truncated = False
        if suffix == ".pdf":
            file_type = "pdf"
            media_type = "application/pdf"
            pdf_limit = int(arguments.get("limit", 10))
            if pdf_limit > self._MAX_PDF_PAGES_PER_CALL:
                raise ValueError("PDF inspection is limited to 20 pages per call.")
            content, metadata, page_truncated = self._read_pdf(
                raw, start, pdf_limit, preserve_layout=preserve_layout
            )
        elif suffix in self._OFFICE_SUFFIXES:
            self.validate_office_archive(raw)
            file_type = suffix[1:]
            media_type = {
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".pptx": (
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation"
                ),
            }[suffix]
            if suffix == ".docx":
                content, metadata, page_truncated = self._read_docx(raw, start, limit)
            elif suffix == ".xlsx":
                content, metadata, page_truncated = self._read_xlsx(
                    raw,
                    str(section) if section is not None else None,
                    start,
                    limit,
                    include_styles=include_styles,
                )
            else:
                content, metadata, page_truncated = self._read_pptx(raw, start, limit)
        else:
            text = raw.decode("utf-8-sig")
            content = text
            if suffix in {".json", ".jsonld"}:
                parsed: object = json.loads(text)
                file_type = "json"
                media_type = "application/ld+json" if suffix == ".jsonld" else "application/json"
                metadata = {
                    "root_type": type(parsed).__name__,
                    "item_count": (
                        len(cast(dict[str, object] | list[object], parsed))
                        if isinstance(parsed, (dict, list))
                        else None
                    ),
                }
            elif suffix == ".csv":
                file_type = "csv"
                media_type = "text/csv"
                metadata = self._csv_metadata(text)
            elif suffix in {".md", ".markdown"}:
                file_type = "markdown"
                media_type = "text/markdown"
                metadata = {"line_count": len(text.splitlines())}
            elif suffix in {".txt", ".log"}:
                file_type = "text"
                media_type = mimetypes.guess_type(target.name)[0] or "text/plain"
                metadata = {"line_count": len(text.splitlines())}
        if suffix in self._OFFICE_SUFFIXES | {".pdf"}:
            visible = content[char_offset : char_offset + max_chars]
            next_char_offset = char_offset + len(visible)
            if next_char_offset < len(content):
                metadata["next_start"] = start
                metadata["next_char_offset"] = next_char_offset
            else:
                metadata["next_char_offset"] = None
        else:
            visible = content[:max_chars]
        return {
            "path": requested,
            "file_type": file_type,
            **(
                {"structure_warning": STRUCTURE_LOSS_WARNING}
                if suffix in self._OFFICE_SUFFIXES | {".pdf"}
                else {}
            ),
            **(
                {
                    "visual_verification": {
                        "required": True,
                        "scope": "structure_dependent_conclusions",
                        "performed_by_this_tool": False,
                        "next_action": (
                            "After text screening, actively choose read_document or view_pdf_page "
                            "to inspect relevant source pages for structure-dependent conclusions, "
                            "including "
                            "applicable headers and footnotes, before relying on extracted content."
                            if suffix == ".pdf"
                            else "After text screening, actively choose read_document to render "
                            "and inspect relevant source pages/sheets/slides for "
                            "structure-dependent conclusions. "
                            "This tool extracts content only; it does not render Office documents. "
                            "If no renderer or source images are available, report incomplete "
                            "visual verification; do not present text-only findings as verified."
                        ),
                    }
                }
                if suffix in self._OFFICE_SUFFIXES | {".pdf"}
                else {}
            ),
            "media_type": media_type,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "total_bytes": len(raw),
            "content": visible,
            "truncated": page_truncated or char_offset + len(visible) < len(content),
            "validation": "parsed",
            "metadata": metadata,
        }

    @staticmethod
    def validate_office_archive(raw: bytes) -> None:
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                members = archive.infolist()
                if len(members) > 2_000 or sum(item.file_size for item in members) > 60_000_000:
                    raise ValueError("Office archive exceeds safe expansion limits.")
        except zipfile.BadZipFile as error:
            raise ValueError("Invalid Office archive.") from error

    @staticmethod
    def _read_docx(raw: bytes, start: int, limit: int) -> tuple[str, dict[str, Any], bool]:
        from docx import Document
        from docx.table import Table

        document = Document(io.BytesIO(raw))
        lines: list[str] = []
        count = 0
        has_more = False
        for block in document.iter_inner_content():
            if isinstance(block, Table):
                values = [" | ".join(cell.text for cell in row.cells) for row in block.rows]
            else:
                values = [block.text]
            for value in values:
                if not value.strip():
                    continue
                count += 1
                if start <= count < start + limit:
                    lines.append(f"{count}: {value}")
                elif count >= start + limit:
                    has_more = True
                    break
            if has_more:
                break
        return (
            "\n".join(lines),
            {
                "start": start,
                "returned_items": len(lines),
                "next_start": start + len(lines) if has_more else None,
            },
            has_more,
        )

    @staticmethod
    def _read_xlsx(
        raw: bytes, section: str | None, start: int, limit: int, *, include_styles: bool = False
    ) -> tuple[str, dict[str, Any], bool]:
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=False)
        try:
            names = workbook.sheetnames
            if section is not None and section not in names:
                raise ValueError(f"Worksheet not found: {section}. Available: {', '.join(names)}")
            sheet = workbook[section or names[0]]
            lines: list[str] = []
            has_more = False
            for row_number, row in enumerate(
                sheet.iter_rows(values_only=not include_styles), start=1
            ):
                if row_number < start:
                    continue
                if row_number >= start + limit:
                    has_more = True
                    break
                if include_styles:
                    cells: list[str] = []
                    for raw_cell in row:
                        cell = cast(Any, raw_cell)
                        value = "" if cell.value is None else str(cell.value)
                        fill = InspectFileTool._xlsx_fill_label(cell)
                        if value or fill:
                            cells.append(
                                f"{cell.coordinate}={value or '<empty>'}"
                                + (f" [fill={fill}]" if fill else "")
                            )
                else:
                    cells = ["" if value is None else str(value) for value in row]
                    while cells and not cells[-1]:
                        cells.pop()
                lines.append(f"{row_number}: " + " | ".join(cells))
            return (
                "\n".join(lines),
                {
                    "worksheets": names,
                    "section": sheet.title,
                    "include_styles": include_styles,
                    "start": start,
                    "returned_items": len(lines),
                    "next_start": start + len(lines) if has_more else None,
                },
                has_more,
            )
        finally:
            workbook.close()

    @staticmethod
    def _xlsx_fill_label(cell: Any) -> str | None:
        fill = cell.fill
        if fill is None or fill.patternType != "solid":
            return None
        color = fill.fgColor
        if color.type == "rgb" and isinstance(color.rgb, str):
            return f"#{color.rgb[-6:].upper()}"
        if color.type == "indexed":
            return f"indexed:{color.indexed}"
        if color.type == "theme":
            return f"theme:{color.theme},tint:{color.tint}"
        return None

    @staticmethod
    def _read_pptx(raw: bytes, start: int, limit: int) -> tuple[str, dict[str, Any], bool]:
        from pptx import Presentation

        presentation = Presentation(io.BytesIO(raw))
        total = len(presentation.slides)
        lines: list[str] = []
        for number in range(start, min(total, start + limit - 1) + 1):
            slide = presentation.slides[number - 1]
            pieces: list[str] = []
            for shape in slide.shapes:
                typed_shape = cast(Any, shape)
                if typed_shape.has_text_frame and typed_shape.text.strip():
                    pieces.append(str(typed_shape.text.strip()))
                if typed_shape.has_table:
                    pieces.extend(
                        " | ".join(str(cell.text) for cell in row.cells)
                        for row in typed_shape.table.rows
                    )
            lines.append(f"Slide {number}: " + "\n".join(pieces))
        has_more = start + limit <= total
        return (
            "\n".join(lines),
            {
                "slide_count": total,
                "start": start,
                "returned_items": len(lines),
                "next_start": start + len(lines) if has_more else None,
            },
            has_more,
        )

    @staticmethod
    def _read_pdf(
        raw: bytes, start: int, limit: int, *, preserve_layout: bool = False
    ) -> tuple[str, dict[str, Any], bool]:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported.")
        page_count = len(reader.pages)
        pages: list[str] = []
        for number in range(start, min(page_count, start + limit - 1) + 1):
            page = reader.pages[number - 1]
            extracted = (
                page.extract_text(extraction_mode="layout")
                if preserve_layout
                else page.extract_text()
            )
            pages.append(f"Page {number}:\n{extracted or ''}")
        has_more = start + limit <= page_count
        pdf_metadata = reader.metadata
        known_metadata: dict[str, object | None] = (
            {
                "title": cast(object, pdf_metadata.title),
                "author": cast(object, pdf_metadata.author),
                "subject": cast(object, pdf_metadata.subject),
                "creator": cast(object, pdf_metadata.creator),
                "producer": cast(object, pdf_metadata.producer),
                "creation_date": cast(object, pdf_metadata.creation_date),
                "modification_date": cast(object, pdf_metadata.modification_date),
            }
            if pdf_metadata is not None
            else {}
        )
        document_metadata = {
            key: str(value)[:500] for key, value in known_metadata.items() if value is not None
        }
        metadata: dict[str, Any] = {
            "page_count": page_count,
            "page_count_basis": "physical_pdf_pages_including_front_matter",
            "start": start,
            "returned_items": len(pages),
            "next_start": start + len(pages) if has_more else None,
            "extraction_mode": "layout" if preserve_layout else "plain",
        }
        if document_metadata:
            metadata["document_metadata"] = document_metadata
        return (
            "\n\n".join(pages),
            metadata,
            has_more,
        )

    @staticmethod
    def _csv_metadata(text: str) -> dict[str, Any]:
        rows = list(csv.reader(io.StringIO(text, newline="")))
        widths = [len(row) for row in rows]
        if widths and any(width != widths[0] for width in widths):
            raise ValueError("CSV rows have inconsistent column counts.")
        return {
            "row_count": len(rows),
            "column_count": widths[0] if widths else 0,
            "header": rows[0] if rows else [],
        }


class WriteTextFileTool:
    """R1 工作区写入工具, 是否自动批准由 PolicyEngine 决定."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="write_text_file",
            description="Write UTF-8 text to a file inside the configured workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "source_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 32,
                        "uniqueItems": True,
                    },
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "characters_written": {"type": "integer", "minimum": 0},
                    "derived_from": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "artifact_id": {
                                    "type": "string",
                                    "pattern": "^sha256:[0-9a-f]{64}$",
                                },
                                "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                            },
                            "required": ["path", "artifact_id", "sha256"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["path", "characters_written", "derived_from"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R1_WORKSPACE_WRITE,
            has_side_effects=True,
            supports_idempotency=True,
            side_effect_type=ToolSideEffect.WORKSPACE_WRITE,
            resource_scopes=["workspace:write"],
            idempotency=ToolIdempotency.INTRINSIC,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        target = resolve_workspace_path(context.workspace, str(arguments["path"]))
        expected_sha256 = context.preconditions.get("target_sha256")
        current_bytes = target.read_bytes() if target.is_file() else None
        current_sha256 = (
            hashlib.sha256(current_bytes).hexdigest() if current_bytes is not None else "<absent>"
        )
        if expected_sha256 is not None and current_sha256 != expected_sha256:
            raise RuntimeError("Target changed after approval; a new diff is required.")
        derived_from = [
            _lineage_for_path(context.workspace, str(source_path))
            for source_path in arguments.get("source_paths", [])
        ]
        # 只创建目标文件的父目录, 且目标已通过 workspace 边界校验.
        target.parent.mkdir(parents=True, exist_ok=True)
        content = str(arguments["content"])
        newline = "\r\n" if current_bytes is not None and b"\r\n" in current_bytes else "\n"
        if newline == "\r\n":
            content = content.replace("\r\n", "\n").replace("\n", "\r\n")
        prefix = (
            b"\xef\xbb\xbf"
            if current_bytes is not None and current_bytes.startswith(b"\xef\xbb\xbf")
            else b""
        )
        payload = prefix + content.encode("utf-8")
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        try:
            with os.fdopen(descriptor, "wb") as temporary:
                temporary.write(payload)
                temporary.flush()
                os.fsync(temporary.fileno())
            if target.exists():
                os.chmod(temporary_name, target.stat().st_mode)
            os.replace(temporary_name, target)
        finally:
            try:
                await asyncio.to_thread(os.unlink, temporary_name)
            except FileNotFoundError:
                pass
        return {
            "path": str(target),
            "characters_written": len(str(arguments["content"])),
            "derived_from": [item.model_dump(mode="json") for item in derived_from],
        }


def _lineage_for_path(workspace: Path, requested: str) -> ArtifactLineage:
    source = resolve_workspace_path(workspace, requested)
    if not source.is_file():
        raise FileNotFoundError(f"Lineage source is not a file: {requested}")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    relative = source.relative_to(workspace.resolve()).as_posix()
    return ArtifactLineage(path=relative, artifact_id=f"sha256:{digest}", sha256=digest)
