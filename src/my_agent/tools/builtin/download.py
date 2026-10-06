"""把受限 HTTP(S) 响应保存到当前隔离工作区。"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any, cast

from my_agent.domain.models import (
    RiskLevel,
    SourceReference,
    SourceReferenceKind,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.builtin.files import resolve_workspace_path
from my_agent.tools.external_protocol import WebDownloader
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class WebDownloadTool:
    def __init__(self, client: WebDownloader) -> None:
        self._client = client

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_download",
            description=(
                "Download one approved HTTP(S) resource into a relative workspace path. "
                "Use the returned path and SHA-256 as the local evidence reference."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1},
                    "path": {"type": "string", "minLength": 1, "maxLength": 500},
                    "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
                    "max_bytes": {
                        "type": "integer",
                        "minimum": 1_024,
                        "maximum": 25_000_000,
                    },
                },
                "required": ["url", "path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "path": {"type": "string"},
                    "status_code": {"type": "integer"},
                    "content_type": {"type": "string"},
                    "total_bytes": {"type": "integer", "minimum": 0},
                    "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                },
                "required": [
                    "url",
                    "path",
                    "status_code",
                    "content_type",
                    "total_bytes",
                    "sha256",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.NETWORK_READ,
            resource_scopes=["network:http:read", "workspace:write"],
            timeout_seconds=65,
            max_concurrency=2,
            max_result_bytes=32_768,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        requested_path = Path(str(arguments["path"]))
        if requested_path.is_absolute():
            raise ValueError("Download path must be relative to the workspace.")
        target = resolve_workspace_path(context.workspace, str(requested_path))
        if target.exists() or target.is_symlink():
            raise FileExistsError("Download target already exists; choose a new path.")
        await context.report_progress(
            ToolProgress(completed=0, total=1, unit="download", message="downloading")
        )
        result = await self._client.download(
            str(arguments["url"]),
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            max_bytes=int(arguments.get("max_bytes", 10_000_000)),
        )
        if result.status_code < 200 or result.status_code >= 300:
            raise RuntimeError(f"Download returned HTTP {result.status_code}.")
        if result.truncated:
            raise ValueError("Download exceeds the configured byte limit; no file was written.")
        await context.report_progress(
            ToolProgress(completed=0, total=1, unit="download", message="saving")
        )
        _atomic_write(target, result.content)
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="download", message="saved")
        )
        return {
            "url": result.url,
            "path": str(target),
            "status_code": result.status_code,
            "content_type": result.content_type,
            "total_bytes": len(result.content),
            "sha256": hashlib.sha256(result.content).hexdigest(),
        }

    def source_references(self, result: Any) -> list[SourceReference]:
        payload = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        return [
            SourceReference(
                kind=SourceReferenceKind.PAGE_READ,
                url=str(payload["url"]),
                status_code=int(payload["status_code"]),
            )
        ]


def _atomic_write(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix="download-", dir=target.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # A hard link publishes the complete temp file only if the target is still absent.
        # Unlike os.replace, it cannot silently overwrite an existing user file.
        os.link(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
