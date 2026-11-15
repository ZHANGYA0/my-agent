"""面向代码任务的有界 workspace 浏览与文本检索工具。"""

from __future__ import annotations

import asyncio
import fnmatch
import io
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pathspec import GitIgnoreSpec

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.tools.builtin.files import (
    STRUCTURE_LOSS_WARNING,
    InspectFileTool,
    is_sensitive_workspace_path,
    read_bytes_bounded,
    resolve_workspace_path,
)
from my_agent.tools.protocol import ToolExecutionContext

_IGNORED_DIRECTORIES = {
    ".git",
    ".my-agent",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
}


class ListWorkspaceFilesTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="list_workspace_files",
            description=(
                "List bounded repository files inside the workspace without reading content. "
                "Generated dependency and internal state directories are excluded. "
                "Pass next_cursor to continue when the listing is truncated."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "default": "."},
                    "pattern": {"type": "string", "default": "*"},
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "default": 200,
                    },
                    "max_files_scanned": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20_000,
                        "default": 5_000,
                    },
                    "cursor": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "files": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "bytes": {"type": "integer", "minimum": 0},
                            },
                            "required": ["path", "bytes"],
                            "additionalProperties": False,
                        },
                    },
                    "truncated": {"type": "boolean"},
                    "next_cursor": {"type": ["integer", "null"]},
                },
                "required": ["path", "files", "truncated", "next_cursor"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read"],
            max_concurrency=4,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._execute_sync, arguments, context)

    def _execute_sync(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        requested = str(arguments.get("path", "."))
        root = context.workspace.resolve()
        start = resolve_workspace_path(root, requested)
        if not start.is_dir():
            raise NotADirectoryError(f"Workspace path is not a directory: {requested}")
        pattern = str(arguments.get("pattern", "*"))
        limit = int(arguments.get("max_results", 200))
        scan_limit = int(arguments.get("max_files_scanned", 5_000))
        cursor = int(arguments.get("cursor", 0))
        files: list[dict[str, Any]] = []
        truncated = False
        next_cursor: int | None = None
        for scanned, path in enumerate(_workspace_files(root, start), start=1):
            if scanned <= cursor:
                continue
            if scanned - cursor > scan_limit:
                truncated = True
                next_cursor = scanned - 1
                break
            relative = path.relative_to(root).as_posix()
            if not fnmatch.fnmatch(relative, pattern) and not fnmatch.fnmatch(path.name, pattern):
                continue
            files.append({"path": relative, "bytes": path.stat().st_size})
            if len(files) >= limit:
                truncated = True
                next_cursor = scanned
                break
        return {
            "path": requested,
            "files": files,
            "truncated": truncated,
            "next_cursor": next_cursor,
        }


class SearchWorkspaceTextTool:
    _MAX_FILE_BYTES = 1_000_000

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="search_workspace_text",
            description=(
                "Search a literal string in bounded UTF-8 workspace files or one PDF file. "
                "A PDF match includes page, line, column, and a short preview. PDF scans "
                "at most 100 pages per call; pass next_cursor to continue. Directory searches "
                "cover UTF-8 files only. PDF search covers extracted text only, not OCR of "
                "images or diagrams."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 500},
                    "path": {"type": "string", "default": "."},
                    "pattern": {"type": "string", "default": "*"},
                    "case_sensitive": {"type": "boolean", "default": True},
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "default": 50,
                    },
                    "offset_results": {"type": "integer", "minimum": 0, "default": 0},
                    "cursor": {"type": "string", "pattern": "^[1-9][0-9]*:[0-9]+$"},
                    "max_files_scanned": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20_000,
                        "default": 1_000,
                    },
                    "max_pdf_pages_scanned": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "default": 50,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "matches": {"type": "array", "items": {"type": "object"}},
                    "scanned_files": {"type": "integer", "minimum": 0},
                    "skipped_files": {"type": "integer", "minimum": 0},
                    "truncated": {"type": "boolean"},
                    "next_offset_results": {"type": ["integer", "null"]},
                    "next_cursor": {"type": ["string", "null"]},
                    "scanned_pages": {"type": "integer", "minimum": 0},
                    "structure_warning": {"type": "string"},
                    "pdf_coverage": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "scope": {"const": "extracted_text_only_no_ocr"},
                            "page_count": {"type": "integer", "minimum": 0},
                            "first_scanned_page": {"type": ["integer", "null"]},
                            "last_scanned_page": {"type": ["integer", "null"]},
                            "empty_text_pages": {"type": "array", "items": {"type": "integer"}},
                            "text_capped_pages": {"type": "array", "items": {"type": "integer"}},
                            "warning": {"type": "string"},
                        },
                        "required": [
                            "path",
                            "scope",
                            "page_count",
                            "first_scanned_page",
                            "last_scanned_page",
                            "empty_text_pages",
                            "text_capped_pages",
                            "warning",
                        ],
                        "additionalProperties": False,
                    },
                },
                "required": ["matches", "scanned_files", "skipped_files", "truncated"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read"],
            max_concurrency=4,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._execute_sync, arguments, context)

    def _execute_sync(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        query = str(arguments["query"])
        requested = str(arguments.get("path", "."))
        pattern = str(arguments.get("pattern", "*"))
        case_sensitive = bool(arguments.get("case_sensitive", True))
        limit = int(arguments.get("max_results", 50))
        offset_results = int(arguments.get("offset_results", 0))
        if "cursor" in arguments and offset_results:
            raise ValueError("Use cursor or offset_results, not both.")
        cursor_parts = str(arguments["cursor"]).split(":") if "cursor" in arguments else []
        cursor_file = int(cursor_parts[0]) if cursor_parts else 0
        cursor_line = int(cursor_parts[1]) if cursor_parts else 0
        scan_limit = int(arguments.get("max_files_scanned", 1_000))
        root = context.workspace.resolve()
        start = resolve_workspace_path(root, requested)
        if start.is_file() and start.suffix.casefold() == ".pdf":
            return self._search_pdf(
                start,
                root,
                needle=query if case_sensitive else query.casefold(),
                case_sensitive=case_sensitive,
                limit=limit,
                offset_results=offset_results,
                cursor_page=cursor_file,
                cursor_line=cursor_line,
                max_pages=int(arguments.get("max_pdf_pages_scanned", 50)),
            )
        if not start.is_dir() and not start.is_file():
            raise NotADirectoryError(f"Workspace path is not a directory: {requested}")
        needle = query if case_sensitive else query.casefold()
        matches: list[dict[str, Any]] = []
        scanned = 0
        skipped = 0
        truncated = False
        matching_lines = 0
        next_cursor: str | None = None
        paths = [start] if start.is_file() else _workspace_files(root, start)
        for visited, path in enumerate(paths, start=1):
            if cursor_file and visited < cursor_file:
                continue
            if visited - (cursor_file - 1 if cursor_file else 0) > scan_limit:
                truncated = True
                next_cursor = f"{visited}:0"
                break
            relative = path.relative_to(root).as_posix()
            if not fnmatch.fnmatch(relative, pattern) and not fnmatch.fnmatch(path.name, pattern):
                continue
            if path.stat().st_size > self._MAX_FILE_BYTES:
                skipped += 1
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                skipped += 1
                continue
            scanned += 1
            for line_number, line in enumerate(content.splitlines(), start=1):
                if visited == cursor_file and line_number <= cursor_line:
                    continue
                haystack = line if case_sensitive else line.casefold()
                column = haystack.find(needle)
                if column < 0:
                    continue
                matching_lines += 1
                if matching_lines <= offset_results:
                    continue
                matches.append(
                    {
                        "path": relative,
                        "line": line_number,
                        "column": column + 1,
                        "preview": line[:300],
                    }
                )
                if len(matches) >= limit:
                    truncated = True
                    next_cursor = f"{visited}:{line_number}"
                    break
            if truncated:
                break
        return {
            "matches": matches,
            "scanned_files": scanned,
            "skipped_files": skipped,
            "truncated": truncated,
            "next_cursor": next_cursor,
            "next_offset_results": (
                offset_results + len(matches) if len(matches) >= limit else None
            ),
        }

    @staticmethod
    def _search_pdf(
        path: Path,
        root: Path,
        *,
        needle: str,
        case_sensitive: bool,
        limit: int,
        offset_results: int,
        cursor_page: int,
        cursor_line: int,
        max_pages: int,
    ) -> dict[str, Any]:
        raw = read_bytes_bounded(
            path,
            InspectFileTool.MAX_PDF_SOURCE_BYTES,
            "PDF search is limited to 64 MiB files.",
        )
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported.")
        page_count = len(reader.pages)
        first_page = cursor_page or 1
        matches: list[dict[str, Any]] = []
        matching_lines = 0
        scanned_pages = 0
        empty_text_pages: list[int] = []
        text_capped_pages: list[int] = []
        next_cursor: str | None = None
        relative = path.relative_to(root).as_posix()
        for page_number in range(first_page, page_count + 1):
            if scanned_pages >= max_pages:
                next_cursor = f"{page_number}:0"
                break
            scanned_pages += 1
            extracted = reader.pages[page_number - 1].extract_text() or ""
            if not extracted.strip():
                empty_text_pages.append(page_number)
            if len(extracted) > 1_000_000:
                text_capped_pages.append(page_number)
            content = extracted[:1_000_000]
            for line_number, line in enumerate(content.splitlines(), start=1):
                if page_number == cursor_page and line_number <= cursor_line:
                    continue
                haystack = line if case_sensitive else line.casefold()
                column = haystack.find(needle)
                if column < 0:
                    continue
                matching_lines += 1
                if matching_lines <= offset_results:
                    continue
                matches.append(
                    {
                        "path": relative,
                        "page": page_number,
                        "line": line_number,
                        "column": column + 1,
                        "preview": line[:300],
                    }
                )
                if len(matches) >= limit:
                    next_cursor = f"{page_number}:{line_number}"
                    break
            if next_cursor is not None:
                break
        return {
            "matches": matches,
            "scanned_files": 1,
            "scanned_pages": scanned_pages,
            "structure_warning": STRUCTURE_LOSS_WARNING,
            "pdf_coverage": {
                "path": relative,
                "scope": "extracted_text_only_no_ocr",
                "page_count": page_count,
                "first_scanned_page": first_page if scanned_pages else None,
                "last_scanned_page": first_page + scanned_pages - 1 if scanned_pages else None,
                "empty_text_pages": empty_text_pages,
                "text_capped_pages": text_capped_pages,
                "warning": (
                    "Only extracted text was searched; image/diagram text was not OCRed. "
                    "text_capped_pages lists pages whose extracted text exceeded the search cap."
                ),
            },
            "skipped_files": 0,
            "truncated": next_cursor is not None,
            "next_cursor": next_cursor,
            "next_offset_results": (
                offset_results + len(matches) if len(matches) >= limit else None
            ),
        }


def _workspace_files(root: Path, start: Path) -> Iterator[Path]:
    ignore = _load_gitignore(root)
    for current, directories, names in os.walk(start, followlinks=False):
        directories[:] = sorted(
            name
            for name in directories
            if name not in _IGNORED_DIRECTORIES and not (Path(current) / name).is_symlink()
        )
        for name in sorted(names):
            resolved = (Path(current) / name).resolve()
            if not resolved.is_relative_to(root) or not resolved.is_file():
                continue
            relative = resolved.relative_to(root).as_posix()
            if is_sensitive_workspace_path(root, resolved) or (
                ignore is not None and ignore.match_file(relative)
            ):
                continue
            yield resolved


def _load_gitignore(root: Path) -> GitIgnoreSpec | None:
    path = root / ".gitignore"
    if not path.is_file() or path.stat().st_size > 1_000_000:
        return None
    try:
        return GitIgnoreSpec.from_lines(path.read_text(encoding="utf-8-sig").splitlines())
    except (OSError, UnicodeDecodeError):
        return None
