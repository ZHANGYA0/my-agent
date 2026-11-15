"""Bound tool delivery only at model-input assembly; events retain full output."""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import UUID

from my_agent.context.protocol import TokenEstimator
from my_agent.context.tool_text import render_tool_result
from my_agent.domain.models import ModelInputItem, ToolSpec
from my_agent.tools.result_paging import ResultView, read_page, result_fits, serialize_result


def project_tool_result(
    item: ModelInputItem,
    run_id: UUID,
    spec: ToolSpec | None,
    estimator: TokenEstimator | None = None,
) -> ModelInputItem:
    if item.kind != "tool_result" or not item.content or not item.call_id:
        return item
    literal = bool(spec and spec.output_schema.get("type") == "string" and not item.is_error)
    fits = result_fits(
        item.name or "tool",
        item.call_id,
        max_bytes=spec.max_result_bytes if spec else 65_536,
        estimator=estimator,
        literal=literal,
    )
    if fits(item.content):
        if literal:
            return item.model_copy(deep=True)
        return item.model_copy(update={"content": render_tool_result(item.content)})
    ref = f"tool-event://{item.source_run_id or run_id}/{item.call_id}"
    try:
        value = json.loads(item.content)
    except (ValueError, RecursionError):
        value = None
    data = cast(dict[str, Any], value) if isinstance(value, dict) else {}
    extra: dict[str, Any] = {
        "status": "failed" if item.is_error else "completed",
        "delivery_status": "partial",
        "result_ref": ref,
        "recoverable": True,
        "total_bytes": len(item.content.encode("utf-8")),
        "available_operations": ["tool_result_read", "tool_result_search"],
    }
    # Action/coverage facts remain visible independently of the long body, but
    # are included in the same final budget, never in an unbounded side channel.
    for key in (
        "url",
        "status_code",
        "mode",
        "source",
        "source_coverage",
        "coverage_guidance",
        "total_characters",
        "extraction_limit_characters",
        "extraction_may_be_truncated",
        "path",
        "source_sha256",
        "start",
        "next_start",
        "page_count",
        "document_images",
        "visual_evidence",
        "media_observations",
        "error_type",
        "capture_error",
        "exit_code",
        "timed_out",
        "stdout_ref",
        "stderr_ref",
        "stdout_total_bytes",
        "stderr_total_bytes",
    ):
        if key in data:
            extra[key] = data[key]
    # Browser continuation identity must survive long HTML delivery; it is not
    # a source API's pagination field and must not be inferred for other tools.
    if item.name in {"browser_render", "browser_interact"} and isinstance(data.get("page_id"), str):
        extra["page_id"] = data["page_id"]
    if isinstance(data.get("truncated"), bool):
        extra["source_truncated"] = data["truncated"]
    if isinstance(data.get("source_response"), dict):
        extra["source_response"] = {**data["source_response"], "excerpt": ""}
        extra["error_summary"] = data.get("guidance")
    if item.name in {"web_search", "exa_search"} and isinstance(data.get("results"), list):
        entries: list[dict[str, Any]] = []
        hits = cast(list[Any], data["results"])
        for rank, hit in enumerate(hits, 1):
            if not isinstance(hit, dict):
                continue
            entry = cast(dict[str, Any], hit)
            candidate: dict[str, Any] = {
                "rank": rank,
                "title": str(entry.get("title", ""))[:120],
                "url": entry.get("url"),
            }
            if len(serialize_result([*entries, candidate]).encode("utf-8")) <= 1000:
                entries.append(candidate)
        extra["search_result_index"] = {"items": entries, "omitted_count": len(hits) - len(entries)}
    view = ResultView.from_text(item.content)
    try:
        # Initial delivery has NO line-count cap. A huge single line is handled
        # by the shared byte/token budget with an exact character-bound cursor.
        page = read_page(view, ref, fits, limit=max(1, len(view.starts)), extra=extra)
    except ValueError:
        page = {
            "delivery_status": "partial",
            "status": extra["status"],
            "result_ref": ref,
            "ref": ref,
            "recoverable": True,
            "content": "",
            "total_bytes": extra["total_bytes"],
            "total_chars": len(view.text),
            "returned_chars": 0,
            "total_lines": len(view.starts),
            "has_more": True,
            "next_cursor": view.cursor(ref, 0),
            "guidance": "Saved output only, not source/API pagination. Read/search ref; "
            "do not rerun the original action.",
        }
        if "page_id" in extra:
            page["page_id"] = extra["page_id"]
        if not fits(page):
            raise ValueError("Context budget cannot hold tool-result recovery metadata.") from None
    return item.model_copy(update={"content": render_tool_result(page)})
