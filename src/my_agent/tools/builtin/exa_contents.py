"""Bounded, source-preserving extraction for a known public URL via Exa."""

from __future__ import annotations

from typing import Any, cast

from my_agent.domain.models import (
    RiskLevel,
    SourceReference,
    SourceReferenceKind,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.adapters.exa_contents import ExaContentsClient
from my_agent.tools.protocol import ToolExecutionContext


class ExaContentsTool:
    def __init__(self, client: ExaContentsClient) -> None:
        self._client = client

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="exa_contents",
            description=(
                "Extract a known public HTTP(S) URL through Exa when web_fetch cannot read "
                "it. Default highlights are brief; use mode=text for exact wording or bounded "
                "document text. Exa may serve cached content; the returned URL is the source, "
                "not proof of a live visit. Return the entire received extraction without "
                "local slicing. Large results are saved once and displayed in local pages; "
                "continue with tool_result_read(ref, cursor=next_cursor) or tool_result_search, "
                "not another Exa request. "
                "Text extraction may omit navigation and next-page/filter URLs. A listing "
                "extraction covers the returned page content only. "
                "Set include_links=true to discover up to 40 source-declared page links. "
                "Set max_age_hours=0 only when a fresh crawl is needed, -1 for cache only, "
                "or a positive number for maximum cache age; omit for normal fallback behavior. "
                "For visual evidence, set include_images=true to return "
                "up to 40 page image URLs with alt text in page order. These are discovery "
                "links; no images are attached."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1},
                    "mode": {"type": "string", "enum": ["highlights", "text"]},
                    "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
                    "include_images": {"type": "boolean"},
                    "include_links": {"type": "boolean"},
                    "max_age_hours": {"type": "integer", "minimum": -1, "maximum": 720},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "mode": {"type": "string", "enum": ["highlights", "text"]},
                    "content": {"type": "string"},
                    "source": {"type": "string"},
                    "total_characters": {"type": "integer", "minimum": 0},
                    "source_coverage": {"type": "string", "enum": ["unverified"]},
                    "extraction_limit_characters": {"type": ["integer", "null"]},
                    "extraction_may_be_truncated": {"type": "boolean"},
                    "coverage_guidance": {"type": "string"},
                    "page_links": {
                        "type": "array",
                        "maxItems": 40,
                        "items": {"type": "string", "minLength": 1, "maxLength": 4096},
                    },
                    "page_links_may_be_incomplete": {"const": True},
                    "image_links": {
                        "type": "array",
                        "maxItems": 40,
                        "items": {
                            "type": "object",
                            "properties": {"url": {"type": "string"}, "alt": {"type": "string"}},
                            "required": ["url", "alt"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": [
                    "url",
                    "mode",
                    "content",
                    "source",
                    "total_characters",
                    "source_coverage",
                    "image_links",
                    "extraction_limit_characters",
                    "extraction_may_be_truncated",
                    "coverage_guidance",
                    "page_links",
                    "page_links_may_be_incomplete",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.NETWORK_READ,
            resource_scopes=["network:http:read"],
            record_page_url_fields=["url"],
            timeout_seconds=65,
            max_concurrency=4,
            max_result_bytes=262_144,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        del context
        if "offset_chars" in arguments:
            raise ValueError(
                "offset_chars is no longer supported. Continue reading the saved "
                "result with tool_result_read/ref/cursor or tool_result_search."
            )
        result = await self._client.extract(
            str(arguments["url"]),
            mode=str(arguments.get("mode", "highlights")),
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            include_images=bool(arguments.get("include_images", False)),
            **({"include_links": True} if arguments.get("include_links") else {}),
            **(
                {"max_age_hours": arguments["max_age_hours"]}
                if "max_age_hours" in arguments
                else {}
            ),
        )
        content = str(result["content"])
        return {
            "url": result["url"],
            "mode": result["mode"],
            "page_links": result.get("page_links", []),
            "page_links_may_be_incomplete": True,
            "content": content,
            "source": result["source"],
            "image_links": result["image_links"],
            "total_characters": len(content),
            "source_coverage": "unverified",
            "extraction_limit_characters": result["extraction_limit_characters"],
            "extraction_may_be_truncated": result["extraction_may_be_truncated"],
            "coverage_guidance": (
                "The entire received extraction is returned without local slicing. "
                "total_characters counts this extraction. "
                "Any display pagination covers the saved tool result only; continue with "
                "tool_result_read/ref/cursor or tool_result_search without refetching Exa. "
                "Highlights are excerpts. Exa text may omit source content, navigation, "
                "next-page links and filters even without a requested character limit. "
                "page_links preserve returned hrefs (possibly relative), limited to 40, "
                "and may be incomplete. Cached/crawled status describes Exa retrieval; "
                "this tool does not verify historical capture time."
            ),
        }

    def source_references(self, result: Any) -> list[SourceReference]:
        payload = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        return [
            SourceReference(
                kind=SourceReferenceKind.PAGE_READ,
                url=str(payload["url"]),
                title=f"Exa extracted content ({str(payload.get('source', 'unknown'))[:60]})",
            )
        ]
