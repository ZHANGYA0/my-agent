"""Bound tool delivery only at model-input assembly; events retain full output."""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import UUID

from my_agent.context.protocol import TokenEstimator
from my_agent.context.tool_result_recovery import reference_metadata
from my_agent.context.tool_text import render_tool_result
from my_agent.domain.context_recovery import saved_fields
from my_agent.domain.models import ModelInputItem, ToolSpec
from my_agent.tools.result_paging import (
    ResultView,
    file_line_count,
    file_page,
    read_page,
    result_fits,
    serialize_result,
)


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
    ref = f"tool-event://{item.source_run_id or run_id}/{item.call_id}"
    inline: Any = item.content
    if item.name in {"read_text_file", "tool_result_read"} and not item.is_error:
        try:
            parsed = json.loads(item.content)
        except (ValueError, RecursionError):
            parsed = None
        file = cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}
        if (
            "source_file" in file
            and "saved_result" not in file
            and isinstance(file.get("content"), str)
            and ("read_range" in file or "range_in_source_file" in file)
        ):
            # Only adapt old events on delivery. Their bytes and cursors remain immutable.
            if item.name == "tool_result_read":
                meta = reference_metadata(item.content, {})
                if "range_in_saved_result" in meta:
                    inline = {**meta, "content": file["content"]}
                    if file.get("next_cursor"):
                        inline["next_cursor"] = file["next_cursor"]
            else:
                text = file.pop("content")
                if "read_range" in file:
                    file["range_in_source_file"] = file.pop("read_range")
                file.update(saved_fields(ref, file_line_count(text), len(text)))
                file["content"] = text
                inline = file
    if fits(inline):
        if literal:
            return item.model_copy(deep=True)
        return item.model_copy(update={"content": render_tool_result(inline)})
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
    view = ResultView.from_text(item.content, tool_name=item.name)

    def display(page: dict[str, Any]) -> dict[str, Any]:
        if not view.source_file or item.is_error:
            return page
        return {
            "delivery_status": "partial",
            "recoverable": True,
            "guidance": "Continue with tool_result_read using saved_result.ref and "
            "cursor=next_cursor. Use tool_result_search to search the saved result.",
            **file_page(view, ref, page),
        }

    try:
        # Initial delivery has NO line-count cap. A huge single line is handled
        # by the shared byte/token budget with an exact character-bound cursor.
        page = read_page(
            view,
            ref,
            lambda value: fits(display(value)),
            limit=max(1, len(view.starts)),
            extra=extra,
        )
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
        if not fits(display(page)):
            raise ValueError("Context budget cannot hold tool-result recovery metadata.") from None
    return item.model_copy(update={"content": render_tool_result(display(page))})
