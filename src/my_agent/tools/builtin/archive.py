"""Bounded historical Web search with explicit capture timestamps."""

from __future__ import annotations

from typing import Any, cast

from my_agent.domain.models import (
    RiskLevel,
    SourceReference,
    SourceReferenceKind,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.adapters.arquivo_search import ArquivoSearchClient
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class WebArchiveSearchTool:
    def __init__(self, client: ArquivoSearchClient) -> None:
        self._client = client

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_archive_search",
            description=(
                "Search timestamped historical Web captures using Arquivo.pt (not Wayback). "
                "A connection failure is not an empty archive search. Use this when a task "
                "asks what a site contained as of a past date or when the live page has changed. "
                "Narrow with a host-name site and inclusive from_date/to_date (YYYY, YYYY-MM, or "
                "YYYY-MM-DD) when known. Results preserve the original URL, "
                "capture time, archive URL, and optional extracted-text URL; open the relevant "
                "archive_url or text_url with web_fetch before relying on it. Use query for "
                "search terms OR url for the exact original page's capture history. Follow "
                "next_offset to reach older captures; an empty filtered page can still have "
                "a next page. archived_http_status is the HTTP status stored at capture time, "
                "not the current archive API status. A 403/404 capture is not the requested "
                "document; even a 200 capture must be checked for challenges or redirects. "
                "An empty exact-URL history does not prove related captures are absent: try "
                "a text query/site search or a known canonical page, then verify its scope."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 600},
                    "url": {"type": "string", "minLength": 1, "maxLength": 4_096},
                    "offset": {"type": "integer", "minimum": 0, "maximum": 10_000},
                    "site": {"type": "string", "minLength": 1, "maxLength": 253},
                    "from_date": {
                        "type": "string",
                        "pattern": "^\\d{4}(?:-\\d{2}(?:-\\d{2})?)?$",
                    },
                    "to_date": {
                        "type": "string",
                        "pattern": "^\\d{4}(?:-\\d{2}(?:-\\d{2})?)?$",
                    },
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 20},
                    "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
                },
                "oneOf": [{"required": ["query"]}, {"required": ["url"]}],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "next_offset": {"type": ["integer", "null"]},
                    "estimated_total": {"type": ["integer", "null"]},
                    "results": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "original_url": {"type": "string"},
                                "archive_url": {"type": "string"},
                                "text_url": {"type": ["string", "null"]},
                                "captured_at": {"type": "string"},
                                "archived_http_status": {
                                    "type": ["integer", "null"], "minimum": 100, "maximum": 599,
                                },
                                "snippet": {"type": "string"},
                            },
                            "required": [
                                "title",
                                "original_url",
                                "archive_url",
                                "text_url",
                                "captured_at",
                                "archived_http_status",
                                "snippet",
                            ],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["query", "results", "next_offset", "estimated_total"],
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
            ToolProgress(completed=0, total=1, unit="search", message="searching archive")
        )
        result = await self._client.search(
            str(arguments.get("query", "")),
            site=str(arguments["site"]) if arguments.get("site") else None,
            from_date=str(arguments["from_date"]) if arguments.get("from_date") else None,
            to_date=str(arguments["to_date"]) if arguments.get("to_date") else None,
            max_results=int(arguments.get("max_results", 5)),
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            url=str(arguments["url"]) if arguments.get("url") else None,
            offset=int(arguments.get("offset", 0)),
        )
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="search", message="archive results received")
        )
        return result.model_dump(mode="json")

    def source_references(self, result: Any) -> list[SourceReference]:
        payload = cast(dict[str, Any], result)
        raw_results = cast(list[dict[str, Any]], payload["results"])
        return [
            SourceReference(
                kind=SourceReferenceKind.SEARCH_RESULT,
                url=str(item["archive_url"]),
                title=f"{item['title']} (captured {item['captured_at']})",
                snippet=str(item["snippet"]),
                rank=index,
            )
            for index, item in enumerate(raw_results, start=1)
        ]
