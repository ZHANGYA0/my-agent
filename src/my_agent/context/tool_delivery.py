"""Bound tool delivery only at model-input assembly; events retain full output."""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import UUID

from my_agent.context.compactor import LLMContextCompactor
from my_agent.context.media import image_references
from my_agent.context.protocol import TokenEstimator
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_data_boundary import wrap_tool_data
from my_agent.context.tool_result_recovery import reference_metadata
from my_agent.context.tool_text import render_tool_result
from my_agent.domain.context_recovery import saved_fields
from my_agent.domain.models import ModelInputItem, ModelRequest, ToolCall, ToolSpec
from my_agent.tools.result_paging import (
    ResultView,
    file_line_count,
    file_page,
    read_page,
    result_fits,
    serialize_result,
)

TOOL_BATCH_TOKENS = 20_480


def _batch_cost(items: list[ModelInputItem], estimator: TokenEstimator, model: str) -> int:
    # The main request may materialize images. Summary transport has a different
    # per-result envelope. Count the larger view, without unrelated tool schemas.
    request = ModelRequest(model=model, instructions="", items=items)
    main = estimator.estimate_request(request) - estimator.estimate_request(
        request.model_copy(update={"items": []})
    )
    return max(main, estimator.estimate_items([LLMContextCompactor.history_item(x) for x in items]))


def _omissions(batch: list[ModelInputItem], run_id: UUID, tools: set[str]) -> list[ModelInputItem]:
    guidance = "Batch result limit exceeded. Bodies omitted."
    readers = [name for name in ("tool_result_read", "tool_result_search") if name in tools]
    if readers:
        guidance += " Use " + " or ".join(readers) + " on saved refs in smaller groups."
    guidance += " Do not repeat actions to recover history."
    result: list[ModelInputItem] = []
    for item in batch:
        status = item.tool_execution_status or (
            "denied"
            if item.tool_recovery_error == "denied"
            else "failed"
            if item.is_error
            else "completed"
        )
        data: dict[str, object] = {"status": status, "delivery_status": "batch_omitted"}
        if item.tool_recovery_error is None and item.call_id:
            data["result_ref"] = f"tool-event://{item.source_run_id or run_id}/{item.call_id}"
        else:
            data["recoverable"] = False
        if not result:
            data["guidance"] = guidance
        result.append(
            item.model_copy(
                update={
                    "content": render_tool_result(data),
                    "batch_omitted": True,
                    # Only framework metadata remains, no external output.
                    "context_trust": "original",
                }
            )
        )
    return result


def minimum_batch_tokens(
    calls: list[ToolCall], run_id: UUID, estimator: TokenEstimator, model: str
) -> int:
    """Bound the most expensive omission receipt before any call is started."""
    # Include the longest possible status, error flag and recovery guidance.
    items = [
        ModelInputItem.tool_result(c.call_id, c.name, "", is_error=True).model_copy(
            update={"tool_execution_status": "not_executed"}
        )
        for c in calls
    ]
    receipts = _omissions(items, run_id, {"tool_result_read", "tool_result_search"})
    return _batch_cost(receipts, estimator, model)


def project_tool_batches(
    items: list[ModelInputItem],
    run_id: UUID,
    specs: dict[str, ToolSpec],
    estimator: TokenEstimator | None,
    model: str,
    *,
    for_summary: bool = False,
) -> list[ModelInputItem]:
    """Bound complete model turns, independent of executor chunks or approval pauses."""
    counter = estimator or HeuristicTokenEstimator()
    result: list[ModelInputItem] = []
    batch: list[ModelInputItem] = []
    proposals: set[tuple[UUID, str | None]] = set()

    def flush() -> None:
        if not batch:
            return
        delivered = [
            item.model_copy(update={"content": wrap_tool_data(item.content or "")})
            if item.context_trust == "untrusted_external" and not image_references(item)
            else item
            for item in batch
        ]
        # Standalone observations without their originating model calls do
        # not establish a turn. Do not merge unrelated historical observations.
        if proposals and _batch_cost(delivered, counter, model) > TOOL_BATCH_TOKENS:
            delivered = _omissions(batch, run_id, set(specs))
            if _batch_cost(delivered, counter, model) > TOOL_BATCH_TOKENS:
                raise ValueError("Tool batch cannot fit even the recovery references.")
        elif for_summary:
            delivered = batch
        result.extend(delivered)
        batch.clear()
        proposals.clear()

    # The reducer appends all calls of a model response, then all their results.
    # No ordering assumptions about parallel completions are needed.
    for item in items:
        if item.kind != "tool_result":
            flush()
            if item.kind == "tool_call":
                proposals.add((item.source_run_id or run_id, item.call_id))
            copy = item.model_copy(deep=True)
            if not for_summary and item.context_trust == "untrusted_external":
                copy.content = wrap_tool_data(item.content or "")
            result.append(copy)
        else:
            if (item.source_run_id or run_id, item.call_id) not in proposals:
                flush()
                proposals.clear()
            projected = project_tool_result(item, run_id, specs.get(item.name or ""), counter)
            batch.append(projected if projected is not item else item.model_copy(deep=True))
    flush()
    return result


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
