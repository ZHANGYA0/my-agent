"""面向代码任务的有界 workspace 浏览与文本检索工具。"""

from __future__ import annotations

import asyncio
import fnmatch
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pathspec import GitIgnoreSpec

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.tools.builtin.files import is_sensitive_workspace_path, resolve_workspace_path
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
                "Search a literal string in bounded UTF-8 workspace files. Returns file, line, "
                "column, and a short matching line preview. Pass next_cursor to continue "
                "after a result or file scan limit."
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
        if not start.is_dir():
            raise NotADirectoryError(f"Workspace path is not a directory: {requested}")
        needle = query if case_sensitive else query.casefold()
        matches: list[dict[str, Any]] = []
        scanned = 0
        skipped = 0
        truncated = False
        matching_lines = 0
        next_cursor: str | None = None
        for visited, path in enumerate(_workspace_files(root, start), start=1):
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
