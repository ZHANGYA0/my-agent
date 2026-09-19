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
from my_agent.tools.secrets import DenyAllSecretResolver, SecretResolver


class WebFetchTool:
    def __init__(self, client: WebClient, secrets: SecretResolver | None = None) -> None:
        self._client = client
        self._secrets = secrets or DenyAllSecretResolver()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_fetch",
            description="Fetch bounded text from one approved HTTP or HTTPS URL.",
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1},
                    "timeout_seconds": {"type": "number", "minimum": 0.1, "maximum": 60},
                    "max_bytes": {"type": "integer", "minimum": 1_024, "maximum": 500_000},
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
        result = await self._client.fetch(
            url,
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            max_bytes=int(arguments.get("max_bytes", 200_000)),
            headers=headers,
        )
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="request", message="received")
        )
        return result.model_dump(mode="json")

    def source_references(self, result: Any) -> list[SourceReference]:
        payload = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        return [
            SourceReference(
                kind=SourceReferenceKind.PAGE_READ,
                url=str(payload["url"]),
                status_code=int(payload["status_code"]),
            )
        ]
