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


def _read_bytes_bounded(target: Path, limit: int, error_message: str) -> bytes:
    with target.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(error_message)
    return raw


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
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer", "minimum": 1},
                    "line_count": {"type": "integer", "minimum": 1, "maximum": 200},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={"type": "string"},
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read"],
            max_concurrency=8,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        return await asyncio.to_thread(self._execute_sync, arguments, context)

    def _execute_sync(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        target = resolve_workspace_path(context.workspace, str(arguments["path"]))
        if "start_line" in arguments or "line_count" in arguments:
            start_line = int(arguments.get("start_line", 1))
            line_count = int(arguments.get("line_count", 100))
            selected: list[str] = []
            total_bytes = 0
            with target.open("r", encoding="utf-8-sig") as handle:
                for number, line in enumerate(handle, start=1):
                    if number < start_line:
                        continue
                    if number >= start_line + line_count:
                        break
                    if "\x00" in line:
                        raise ValueError("Binary files cannot be read as raw text.")
                    rendered = f"{number}: {line}"
                    total_bytes += len(rendered.encode("utf-8"))
                    if total_bytes > 65_536:
                        selected.append("[Line range preview capped at 65,536 bytes.]")
                        break
                    selected.append(rendered)
            return "".join(selected)
        raw = _read_bytes_bounded(
            target, 1_000_000, "Raw text reads are limited to 1,000,000 bytes."
        )
        if b"\x00" in raw:
            raise ValueError("Binary files cannot be read as raw text.")
        return raw.decode("utf-8-sig")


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
        return await asyncio.to_thread(self._execute_sync, arguments, context)

    def _execute_sync(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        requested = str(arguments["path"])
        target = resolve_workspace_path(context.workspace, requested)
        raw = _read_bytes_bounded(
            target, self._MAX_SOURCE_BYTES,
            "File inspection is limited to 10 MiB source files.",
        )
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
