"""带结构化来源输出的 Web 搜索工具。"""

from __future__ import annotations

from typing import Any, cast

from my_agent.domain.models import (
    RiskLevel,
    SourceReference,
    SourceReferenceKind,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.external_protocol import WebSearchClient
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class WebSearchTool:
    def __init__(self, client: WebSearchClient) -> None:
        self._client = client

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_search",
            description=(
                "Search the Web for unknown sources. Open important results with web_fetch or "
                "browser_render, and cite the returned URLs in the final answer."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 600},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
                    "language": {
                        "type": "string",
                        "minLength": 2,
                        "maxLength": 20,
                        "pattern": "^[A-Za-z-]+$",
                    },
                    "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "results": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "url": {"type": "string"},
                                "snippet": {"type": "string"},
                            },
                            "required": ["title", "url", "snippet"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["query", "results"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.NETWORK_READ,
            resource_scopes=["network:http:read"],
            timeout_seconds=65,
            max_concurrency=4,
            max_result_bytes=131_072,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        await context.report_progress(
            ToolProgress(completed=0, total=1, unit="search", message="searching")
        )
        result = await self._client.search(
            str(arguments["query"]),
            max_results=int(arguments.get("max_results", 5)),
            language=(str(arguments["language"]) if arguments.get("language") else None),
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
        )
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="search", message="results received")
        )
        return result.model_dump(mode="json")

    def source_references(self, result: Any) -> list[SourceReference]:
        payload = cast(dict[str, Any], result)
        raw_results = cast(list[dict[str, Any]], payload["results"])
        return [
            SourceReference(
                kind=SourceReferenceKind.SEARCH_RESULT,
                url=str(item["url"]),
                title=str(item["title"]),
                snippet=str(item["snippet"]),
                rank=index,
            )
            for index, item in enumerate(raw_results, start=1)
        ]
