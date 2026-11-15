"""Bounded multi-page literal checks without flooding model context."""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any, cast

from my_agent.domain.models import (
    RiskLevel,
    SourceReference,
    SourceReferenceKind,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.external_protocol import WebClient
from my_agent.tools.failures import PublicToolError, ToolFailureCode, http_failure
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress

_MAX_URLS = 100
_MAX_NEEDLES = 10
_MAX_SNIPPET_CHARS = 240


class WebBatchCheckTool:
    """Check a bounded set of public pages for literal strings in one approved action."""

    def __init__(self, client: WebClient) -> None:
        self._client = client

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_batch_check",
            description=(
                "Fetch up to 100 approved public HTTPS pages and check each for the same "
                "case-insensitive literal strings. Returns status, matched strings, and short "
                "snippets and an aggregate summary, not full page bodies. For the same "
                "literal check across a finite URL list, batch independent reads "
                "to reduce model turns; no minimum list size is required. "
                "Matches are literal response-text hits, not file-availability checks. "
                "Match counts cover successful, untruncated responses only. Failed "
                "responses are listed separately with status and available error bodies."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "urls": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1, "maxLength": 4_096},
                        "minItems": 1,
                        "maxItems": _MAX_URLS,
                    },
                    "needles": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1, "maxLength": 200},
                        "minItems": 1,
                        "maxItems": _MAX_NEEDLES,
                    },
                    "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
                    "max_bytes_per_url": {
                        "type": "integer",
                        "minimum": 1_024,
                        "maximum": 500_000,
                    },
                },
                "required": ["urls", "needles"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "checked": {"type": "integer"},
                    "summary": {
                        "type": "object",
                        "properties": {
                            "successful": {"type": "integer"},
                            "failed": {"type": "integer"},
                            "matched_any": {"type": "integer"},
                            "unmatched": {"type": "integer"},
                            "matches_by_needle": {"type": "object"},
                            "status_codes": {"type": "object"},
                            "failures_by_error": {"type": "object"},
                        },
                        "required": [
                            "successful",
                            "failed",
                            "matched_any",
                            "unmatched",
                            "matches_by_needle",
                            "status_codes",
                            "failures_by_error",
                        ],
                        "additionalProperties": False,
                    },
                    "results": {"type": "array"},
                    "request_coverage": {"enum": ["complete", "partial", "unavailable"]},
                    "guidance": {"type": "string"},
                },
                "required": ["checked", "summary", "request_coverage", "guidance", "results"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.NETWORK_READ,
            resource_scopes=["network:http:read"],
            record_page_url_fields=["urls"],
            timeout_seconds=125,
            max_concurrency=2,
            max_result_bytes=262_144,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        urls = [str(item) for item in cast(list[object], arguments["urls"])]
        needles = [str(item) for item in cast(list[object], arguments["needles"])]
        if len(set(urls)) != len(urls):
            raise ValueError("Batch URLs must be unique.")
        if len({needle.casefold() for needle in needles}) != len(needles):
            raise ValueError("Batch needles must be unique ignoring case.")
        folded_needles = [(needle, needle.casefold()) for needle in needles]
        timeout_seconds = float(arguments.get("timeout_seconds", 30))
        max_bytes = int(arguments.get("max_bytes_per_url", 200_000))
        semaphore = asyncio.Semaphore(6)
        await context.report_progress(
            ToolProgress(completed=0, total=len(urls), unit="page", message="checking")
        )

        async def check(index: int, url: str) -> tuple[int, dict[str, Any]]:
            async with semaphore:
                try:
                    page = await self._client.fetch(
                        url,
                        timeout_seconds=timeout_seconds,
                        max_bytes=max_bytes,
                    )
                except Exception as error:
                    return index, {
                        "url": url,
                        "status_code": None,
                        "content_type": "",
                        "truncated": False,
                        "matches": [],
                        "snippets": {},
                        "error": type(error).__name__,
                        "guidance": (
                            error.public_summary
                            if isinstance(error, PublicToolError)
                            else "This page could not be checked; see error for the exception type."
                        ),
                        **(
                            {"source_response": error.source_response.model_dump(mode="json")}
                            if isinstance(error, PublicToolError)
                            and error.source_response is not None
                            else {}
                        ),
                    }
                failure = (
                    http_failure(
                        page.status_code,
                        body=page.body,
                        content_type=page.content_type,
                        allow_source_details=True,
                        truncated=page.truncated,
                    )
                    if not 200 <= page.status_code < 300
                    else PublicToolError(ToolFailureCode.SOURCE_RESPONSE_TRUNCATED)
                    if page.truncated
                    else None
                )
                if failure is not None:
                    return index, {
                        "url": page.url,
                        "status_code": page.status_code,
                        "content_type": page.content_type,
                        "truncated": page.truncated,
                        "matches": [],
                        "snippets": {},
                        "error": failure.code.value,
                        "guidance": failure.public_summary,
                        **(
                            {"source_response": failure.source_response.model_dump(mode="json")}
                            if failure.source_response is not None
                            else {}
                        ),
                    }
                folded = page.body.casefold()
                matches: list[str] = []
                snippets: dict[str, str] = {}
                for original, needle in folded_needles:
                    position = folded.find(needle)
                    if position < 0:
                        continue
                    matches.append(original)
                    start = max(0, position - _MAX_SNIPPET_CHARS // 2)
                    end = min(len(page.body), position + len(original) + _MAX_SNIPPET_CHARS // 2)
                    snippets[original] = " ".join(page.body[start:end].split())
                return index, {
                    "url": page.url,
                    "status_code": page.status_code,
                    "content_type": page.content_type,
                    "truncated": page.truncated,
                    "matches": matches,
                    "snippets": snippets,
                    "error": None,
                }

        indexed = await asyncio.gather(*(check(index, url) for index, url in enumerate(urls)))
        results = [result for _, result in sorted(indexed)]
        successful = [result for result in results if result["error"] is None]
        matches_by_needle = {
            needle: sum(needle in cast(list[str], result["matches"]) for result in successful)
            for needle in needles
        }
        status_codes = Counter(
            str(result["status_code"]) for result in results if result["status_code"] is not None
        )
        matched_any = sum(bool(result["matches"]) for result in successful)
        summary = {
            "successful": len(successful),
            "failed": len(results) - len(successful),
            "matched_any": matched_any,
            "unmatched": len(successful) - matched_any,
            "matches_by_needle": matches_by_needle,
            "status_codes": dict(sorted(status_codes.items())),
            "failures_by_error": dict(
                sorted(
                    Counter(
                        str(result["error"]) for result in results if result["error"] is not None
                    ).items()
                )
            ),
        }
        coverage = (
            "complete"
            if len(successful) == len(results)
            else "partial"
            if successful
            else "unavailable"
        )
        guidance = (
            "Counts cover literal strings in successful, untruncated responses to these "
            "URLs only. Failed responses are excluded from match and unmatched counts; "
            "their statuses and available error bodies are in results. "
            "This is a response-text check, not a file-availability test."
        )
        await context.report_progress(
            ToolProgress(completed=len(urls), total=len(urls), unit="page", message="checked")
        )
        return {
            "checked": len(urls),
            "summary": summary,
            "request_coverage": coverage,
            "guidance": guidance,
            "results": results,
        }

    def source_references(self, result: Any) -> list[SourceReference]:
        payload = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        raw_rows = payload.get("results", [])
        if not isinstance(raw_rows, list):
            return []
        references: list[SourceReference] = []
        for raw_row in cast(list[object], raw_rows):
            if not isinstance(raw_row, dict):
                continue
            row = cast(dict[str, object], raw_row)
            url = row.get("url")
            status_code = row.get("status_code")
            if not isinstance(url, str) or not isinstance(status_code, int):
                continue
            references.append(
                SourceReference(
                    kind=SourceReferenceKind.PAGE_READ,
                    url=url,
                    status_code=status_code,
                )
            )
        return references
