"""显式审批的 HTTP(S) 文本读取工具。"""

from __future__ import annotations

from typing import Any, cast

from my_agent.domain.models import (
    RiskLevel,
    SourceReference,
    SourceReferenceKind,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.external_protocol import WebClient
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress
from my_agent.tools.readable import html_preview
from my_agent.tools.secrets import DenyAllSecretResolver, SecretResolver


class WebFetchTool:
    def __init__(self, client: WebClient, secrets: SecretResolver | None = None) -> None:
        self._client = client
        self._secrets = secrets or DenyAllSecretResolver()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_fetch",
            description=(
                "Fetch one approved HTTP or HTTPS URL. Prefer HTTPS when available. "
                "HTML results include a concise readable_text preview; PDF responses are "
                "parsed into page-labeled text without saving a file (set max_bytes high "
                "enough for the entire PDF, up to 5 MiB and 100 pages). For larger PDFs, "
                "use web_download then inspect_file/search_workspace_text with pagination; "
                "do not repeatedly retry an exceeded reading limit. If direct access fails because "
                "the public URL resolves locally to a private address, use exa_contents "
                "when available; never disable the private-network check. Use tool_result_search "
                "or tool_result_read on the saved result for exact source details."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1},
                    "timeout_seconds": {"type": "number", "minimum": 0.1, "maximum": 60},
                    "max_bytes": {"type": "integer", "minimum": 1_024, "maximum": 5_000_000},
                    "secret_headers": {
                        "type": "object",
                        "additionalProperties": {
                            "type": "string",
                            "pattern": "^secret://[A-Za-z0-9_.-]+$",
                        },
                    },
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "status_code": {"type": "integer"},
                    "content_type": {"type": "string"},
                    "readable_text": {"type": "string"},
                    "readable_truncated": {"type": "boolean"},
                    "body": {"type": "string"},
                    "truncated": {"type": "boolean"},
                    "response_date": {"type": ["string", "null"]},
                    "last_modified": {"type": ["string", "null"]},
                    "etag": {"type": ["string", "null"]},
                },
                "required": ["url", "status_code", "content_type", "body", "truncated"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.NETWORK_READ,
            resource_scopes=["network:http:read", "secret:reference"],
            timeout_seconds=65,
            max_concurrency=4,
            max_result_bytes=262_144,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        await context.report_progress(
            ToolProgress(completed=0, total=1, unit="request", message="fetching")
        )
        url = str(arguments["url"])
        raw_headers = arguments.get("secret_headers", {})
        headers = {
            str(name): self._secrets.resolve(str(reference), tool_name="web_fetch", target_url=url)
            for name, reference in raw_headers.items()
        }
        try:
            result = await self._client.fetch(
                url,
                timeout_seconds=float(arguments.get("timeout_seconds", 30)),
                max_bytes=int(arguments.get("max_bytes", 200_000)),
                headers=headers,
            )
        except PermissionError as error:
            if "non-public network address" in str(error):
                raise PermissionError(
                    "Direct web read blocked: local DNS resolved the target to a non-public "
                    "address. Do not weaken this check. If exa_contents is available, use it "
                    "for independent extraction of this public URL."
                ) from error
            raise
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="request", message="received")
        )
        if "html" not in result.content_type.lower():
            return result.model_dump(mode="json")
        readable, omitted = html_preview(result.body, result.url)
        return {
            "url": result.url,
            "status_code": result.status_code,
            "content_type": result.content_type,
            "readable_text": readable,
            "readable_truncated": omitted,
            "body": result.body,
            "truncated": result.truncated,
            "response_date": result.response_date,
            "last_modified": result.last_modified,
            "etag": result.etag,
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
