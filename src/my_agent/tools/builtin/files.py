"""严格限制在 workspace 内的 UTF-8 文本文件工具."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import mimetypes
from pathlib import Path
from typing import Any, cast

from pypdf import PdfReader

from my_agent.artifacts.models import ArtifactLineage
from my_agent.domain.models import (
    RiskLevel,
    ToolIdempotency,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.protocol import ToolExecutionContext


def resolve_workspace_path(workspace: Path, requested: str) -> Path:
    """解析路径并阻止 `..`、绝对路径等方式逃逸 workspace."""

    root = workspace.resolve()
    target = (root / requested).resolve()
    # 必须在 resolve 后判断, 否则 `folder/../../outside` 可以绕过字符串前缀检查.
    if not target.is_relative_to(root):
        raise PermissionError(f"Path escapes workspace: {requested}")
    return target


class ReadTextFileTool:
    """R0 只读文件工具."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="read_text_file",
            description=(
                "Read raw UTF-8 text inside the workspace. Use inspect_file when JSON, CSV, "
                "Markdown, or PDF structure must be validated."
            ),
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={"type": "string"},
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read"],
            max_concurrency=8,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        return resolve_workspace_path(context.workspace, str(arguments["path"])).read_text(
            encoding="utf-8"
        )


class InspectFileTool:
    """对常见任务文件做受限、真实的内容解析。"""

    _MAX_SOURCE_BYTES = 10 * 1024 * 1024
    _MAX_PDF_PAGES = 100

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="inspect_file",
            description=(
                "Parse and validate a UTF-8 text, Markdown, JSON, CSV, or PDF file inside "
                "the workspace. Returns bounded extracted content and structural metadata."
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
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "file_type": {"enum": ["text", "markdown", "json", "csv", "pdf"]},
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
        requested = str(arguments["path"])
        target = resolve_workspace_path(context.workspace, requested)
        raw = target.read_bytes()
        if len(raw) > self._MAX_SOURCE_BYTES:
            raise ValueError("File inspection is limited to 10 MiB source files.")
        max_chars = int(arguments.get("max_chars", 20_000))
        suffix = target.suffix.casefold()
        metadata: dict[str, Any]
        if suffix == ".pdf":
            file_type = "pdf"
            media_type = "application/pdf"
            content, metadata = self._read_pdf(raw)
        else:
            text = raw.decode("utf-8-sig")
            content = text
            if suffix == ".json":
                parsed: object = json.loads(text)
                file_type = "json"
                media_type = "application/json"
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
            else:
                raise ValueError(
                    "Unsupported file type; expected text, Markdown, JSON, CSV, or PDF."
                )
        visible = content[:max_chars]
        return {
            "path": requested,
            "file_type": file_type,
            "media_type": media_type,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "total_bytes": len(raw),
            "content": visible,
            "truncated": len(content) > len(visible),
            "validation": "parsed",
            "metadata": metadata,
        }

    @classmethod
    def _read_pdf(cls, raw: bytes) -> tuple[str, dict[str, Any]]:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported.")
        page_count = len(reader.pages)
        if page_count > cls._MAX_PDF_PAGES:
            raise ValueError("PDF inspection is limited to 100 pages.")
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n\n".join(pages), {"page_count": page_count}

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
        derived_from = [
            _lineage_for_path(context.workspace, str(source_path))
            for source_path in arguments.get("source_paths", [])
        ]
        # 只创建目标文件的父目录, 且目标已通过 workspace 边界校验.
        target.parent.mkdir(parents=True, exist_ok=True)
        content = str(arguments["content"])
        target.write_text(content, encoding="utf-8")
        return {
            "path": str(target),
            "characters_written": len(content),
            "derived_from": [item.model_dump(mode="json") for item in derived_from],
        }


def _lineage_for_path(workspace: Path, requested: str) -> ArtifactLineage:
    source = resolve_workspace_path(workspace, requested)
    if not source.is_file():
        raise FileNotFoundError(f"Lineage source is not a file: {requested}")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    relative = source.relative_to(workspace.resolve()).as_posix()
    return ArtifactLineage(path=relative, artifact_id=f"sha256:{digest}", sha256=digest)
