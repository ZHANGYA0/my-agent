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
from my_agent.tools.coverage import SOURCE_COVERAGE_GUIDANCE
from my_agent.tools.external_protocol import WebDownloader
from my_agent.tools.failures import (
    PublicFileExistsError,
    PublicToolValueError,
    ToolFailureCode,
    http_failure,
)
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress

MAX_DOWNLOAD_BYTES = 50_000_000


class WebDownloadTool:
    def __init__(self, client: WebDownloader) -> None:
        self._client = client

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_download",
            description=(
                "Download one approved HTTP(S) resource into a relative workspace path. "
                "Use the returned final URL, version headers, path, and SHA-256 as the local "
                "evidence identity; a live file is not automatically a historical version. "
                "The default byte budget is 10 MB; explicitly request up to 50 MB for a larger "
                "document. Downloaded bytes stay on disk, not in the model context."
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
                        "maximum": MAX_DOWNLOAD_BYTES,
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
                    "response_date": {"type": ["string", "null"]},
                    "last_modified": {"type": ["string", "null"]},
                    "etag": {"type": ["string", "null"]},
                    "source_coverage": {"const": "not_verified_by_tool"},
                    "coverage_guidance": {"type": "string"},
                },
                "required": [
                    "url",
                    "path",
                    "status_code",
                    "content_type",
                    "total_bytes",
                    "sha256",
                    "source_coverage",
                    "coverage_guidance",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.NETWORK_READ,
            resource_scopes=["network:http:read", "workspace:write"],
            record_page_url_fields=["url"],
            timeout_seconds=125,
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
            raise PublicFileExistsError(ToolFailureCode.DESTINATION_ALREADY_EXISTS)
        await context.report_progress(
            ToolProgress(completed=0, total=1, unit="download", message="downloading")
        )
        result = await self._client.download(
            str(arguments["url"]),
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            max_bytes=int(arguments.get("max_bytes", 10_000_000)),
        )
        if result.status_code < 200 or result.status_code >= 300:
            raise http_failure(
                result.status_code,
                body=result.content.decode("utf-8", errors="replace"),
                content_type=result.content_type,
                allow_source_details=True,
                truncated=result.truncated,
            )
        if result.truncated:
            raise PublicToolValueError(ToolFailureCode.DOWNLOAD_BYTE_LIMIT)
        await context.report_progress(
            ToolProgress(completed=0, total=1, unit="download", message="saving")
        )
        try:
            _atomic_write(target, result.content)
        except FileExistsError as error:
            raise PublicFileExistsError(ToolFailureCode.DESTINATION_ALREADY_EXISTS) from error
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="download", message="saved")
        )
        return {
            "url": result.url,
            "path": target.relative_to(context.workspace.resolve()).as_posix(),
            "status_code": result.status_code,
            "content_type": result.content_type,
            "total_bytes": len(result.content),
            "sha256": hashlib.sha256(result.content).hexdigest(),
            "response_date": result.response_date,
            "last_modified": result.last_modified,
            "etag": result.etag,
            "source_coverage": "not_verified_by_tool",
            "coverage_guidance": SOURCE_COVERAGE_GUIDANCE,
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
