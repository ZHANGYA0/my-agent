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
                "not proof of a live visit. For long documents, request successive "
                "offset_chars pages of the extraction. A text extraction is capped at 1,000,000 "
                "characters; reaching its end does not prove the source document ends there. "
                "For visual evidence, set include_images=true to return "
                "up to 40 page image URLs with alt text in page order. These are discovery "
                "links, not visual observations or proof of historical page state."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1},
                    "mode": {"type": "string", "enum": ["highlights", "text"]},
                    "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
                    "offset_chars": {"type": "integer", "minimum": 0},
                    "include_images": {"type": "boolean"},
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
                    "truncated": {"type": "boolean"},
                    "next_offset_chars": {"type": ["integer", "null"]},
                    "extraction_limit_characters": {"type": ["integer", "null"]},
                    "extraction_may_be_truncated": {"type": "boolean"},
                    "coverage_guidance": {"type": "string"},
                    "image_links": {
                        "type": "array", "maxItems": 40,
                        "items": {
                            "type": "object",
                            "properties": {"url": {"type": "string"}, "alt": {"type": "string"}},
                            "required": ["url", "alt"], "additionalProperties": False,
                        },
                    },
                },
                "required": [
                    "url", "mode", "content", "source", "total_characters", "truncated",
                    "next_offset_chars", "image_links", "extraction_limit_characters",
                    "extraction_may_be_truncated", "coverage_guidance",
                ],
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
        del context
        result = await self._client.extract(
            str(arguments["url"]),
            mode=str(arguments.get("mode", "highlights")),
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            include_images=bool(arguments.get("include_images", False)),
        )
        content = str(result["content"])
        offset = int(arguments.get("offset_chars", 0))
        visible = content[offset : offset + 100_000]
        next_offset = offset + len(visible)
        return {
            "url": result["url"],
            "mode": result["mode"],
            "content": visible,
            "source": result["source"],
            "image_links": result["image_links"],
            "total_characters": len(content),
            "truncated": next_offset < len(content),
            "next_offset_chars": next_offset if next_offset < len(content) else None,
            "extraction_limit_characters": result["extraction_limit_characters"],
            "extraction_may_be_truncated": result["extraction_may_be_truncated"],
            "coverage_guidance": (
                "Offsets and total_characters describe this extraction only, not verified full "
                "source coverage. If the text limit is reached, missing later content is unknown; "
                "download an accessible legal copy and inspect/search it locally. Highlights "
                "are excerpts, not complete source coverage."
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
