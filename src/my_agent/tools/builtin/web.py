"""显式审批的 HTTP(S) 文本读取工具。"""

from __future__ import annotations

from typing import Any

from my_agent.domain.models import RiskLevel, ToolSideEffect, ToolSpec
from my_agent.tools.external_protocol import WebClient
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class WebFetchTool:
    def __init__(self, client: WebClient) -> None:
        self._client = client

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
            resource_scopes=["network:http:read"],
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
        result = await self._client.fetch(
            str(arguments["url"]),
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            max_bytes=int(arguments.get("max_bytes", 200_000)),
        )
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="request", message="received")
        )
        return result.model_dump(mode="json")
