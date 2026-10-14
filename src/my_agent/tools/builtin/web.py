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
from my_agent.tools.coverage import SOURCE_COVERAGE_GUIDANCE
from my_agent.tools.external_protocol import WebClient
from my_agent.tools.failures import (
    PublicToolError,
    ToolFailureCode,
    external_error_evidence,
    http_failure,
)
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress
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
                "HTML results preserve the original response markup in body, without "
                "HTML-to-text conversion or filtering. "
                "Model context delivery may page the saved result. PDF responses are "
                "parsed into page-labeled text without saving a file (set max_bytes high "
                "enough for the entire PDF, within the byte limit and 100 pages). For larger PDFs, "
                "use web_download then inspect_file/search_workspace_text with pagination; "
                "do not repeatedly retry an exceeded reading limit. If direct access fails because "
                "the public URL resolves locally to a private address, use exa_contents "
                "when available; never disable the private-network check. Use tool_result_search "
                "or tool_result_read on the saved result for exact source details."
                " A source response cut by max_bytes is an error, not local display pagination; "
                "reduce source page size or query scope before retrying paginated data."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1},
                    "timeout_seconds": {"type": "number", "minimum": 0.1, "maximum": 60},
                    "max_bytes": {"type": "integer", "minimum": 1_024,
                                  "maximum": 64 * 1024 * 1024},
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
                    "body": {"type": "string"},
                    "truncated": {"type": "boolean"},
                    "response_date": {"type": ["string", "null"]},
                    "last_modified": {"type": ["string", "null"]},
                    "etag": {"type": ["string", "null"]},
                    "source_coverage": {"const": "not_verified_by_tool"},
                    "coverage_guidance": {"type": "string"},
                },
                "required": ["url", "status_code", "content_type", "body", "truncated",
                             "source_coverage", "coverage_guidance"],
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
                max_bytes=int(arguments.get("max_bytes", 64 * 1024 * 1024)),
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
        if not 200 <= result.status_code < 300:
            raise http_failure(
                result.status_code, body=result.body, content_type=result.content_type,
                allow_source_details=True, secret_values=tuple(headers.values()),
                truncated=result.truncated,
            )
        if result.truncated:
            error = PublicToolError(ToolFailureCode.SOURCE_RESPONSE_TRUNCATED)
            error.source_response = external_error_evidence(
                result.body, content_type=result.content_type,
                secret_values=tuple(headers.values()), truncated=True,
            )
            raise error
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="request", message="received")
        )
        return {
            **result.model_dump(mode="json"),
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
