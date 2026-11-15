"""带结构化来源输出的 Web 搜索工具。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from my_agent.domain.models import (
    RiskLevel,
    SourceReference,
    SourceReferenceKind,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.external_protocol import WebSearchClient, WebSearchResult
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class WebSearchTool:
    def __init__(
        self,
        client: WebSearchClient,
        *,
        result_filter: Callable[[WebSearchResult], WebSearchResult] | None = None,
    ) -> None:
        self._client = client
        self._result_filter = result_filter

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_search",
            description=(
                "Search the Web for unknown sources. Open important results with web_fetch or "
                "browser_render, and cite the returned URLs in the final answer. "
                "For an identified publication whose current host cannot be read, discover "
                "alternate copies using work_title and optional work_author instead of query. "
                "This mode searches only that bibliographic identity; do not put a desired "
                "answer phrase in those fields. Verify alternate-copy identity and access rights."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 600},
                    "work_title": {"type": "string", "minLength": 1, "maxLength": 300},
                    "work_author": {"type": "string", "minLength": 1, "maxLength": 200},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
                    "language": {
                        "type": "string",
                        "minLength": 2,
                        "maxLength": 20,
                        "pattern": "^[A-Za-z-]+$",
                    },
                    "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
                },
                "oneOf": [
                    {
                        "required": ["query"],
                        "not": {
                            "anyOf": [
                                {"required": ["work_title"]},
                                {"required": ["work_author"]},
                            ]
                        },
                    },
                    {"required": ["work_title"], "not": {"required": ["query"]}},
                ],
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
            search_query(arguments),
            max_results=int(arguments.get("max_results", 10 if "work_title" in arguments else 5)),
            language=(str(arguments["language"]) if arguments.get("language") else None),
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
        )
        if self._result_filter is not None:
            result = self._result_filter(result)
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


def search_query(arguments: dict[str, Any]) -> str:
    """Render either an explicit query or a bounded bibliographic identity."""
    if "query" in arguments:
        query = arguments["query"]
        if "work_title" in arguments or "work_author" in arguments:
            raise ValueError("Choose query or work identity, not both.")
        if not isinstance(query, str) or not query.strip() or len(query) > 600:
            raise ValueError("A search query must contain 1 to 600 characters.")
        return query
    title, author = arguments.get("work_title"), arguments.get("work_author", "")
    if not isinstance(title, str) or not title.strip() or len(title) > 300:
        raise ValueError("Work discovery requires a known title of 1 to 300 characters.")
    if not isinstance(author, str) or len(author) > 200:
        raise ValueError("Work author must be a string of at most 200 characters.")
    return " ".join(value.strip() for value in (title, author) if value.strip())
