"""Lossless event storage for pages of immutable, event-backed readable views.

Only the storage representation is compact. Callers and reducers always get the
original serialized response, including its exact metadata and search contexts.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, cast
from uuid import UUID

from my_agent.domain.context_recovery import reference_target
from my_agent.domain.events import AgentEvent, EventType
from my_agent.tools.result_paging import ResultView, serialize_result

_KEY = "_result_slice_v1"


def slice_source(event: AgentEvent) -> tuple[UUID, str] | None:
    """Unsupported/legacy formats keep their complete evidence inline."""
    if reference_target(event) is None:
        return None
    try:
        page = json.loads(event.payload["output"])
        if page.get("view") != "readable-text-v1":
            return None
        ref = page.get("saved_result", page)["ref"]
        match = re.fullmatch(r"tool-event://([^/]+)/(.+)", ref)
        return (UUID(match[1]), match[2]) if match else None
    except (AttributeError, ValueError, TypeError, KeyError):
        return None


def _view(source: AgentEvent) -> ResultView:
    return ResultView.from_text(
        source.payload["output"],
        tool_name=source.payload["call"]["name"],
    )


def _bodies(page: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
    if "matches" in page:
        return [(match, "context") for match in page["matches"]]
    return [(page, "content")]


def pack_page(event: AgentEvent, source: AgentEvent) -> AgentEvent:
    """Only replace verified exact substrings. Never depend on the live file."""
    if (
        source.resolved_conversation_id != event.resolved_conversation_id
        or _KEY in source.payload
        or not source.payload.get("output")
    ):
        return event
    raw = event.payload["output"]
    page: dict[str, Any] = json.loads(raw)
    if serialize_result(page) != raw:
        return event
    try:
        view = _view(source)
        args = event.payload["call"]["arguments"]
        ref = page.get("saved_result", page)["ref"]
        span = page.get("range_in_saved_result", page)
        for item, field in _bodies(page):
            text = item[field]
            if field == "context":
                start = view.position(ref, item["read_cursor"])
            elif args.get("cursor"):
                start = view.position(ref, args["cursor"])
            elif not text:
                start = 0
            else:
                start = view.starts[int(span["start_line"]) - 1]
            end = start + len(text)
            if view.text[start:end] != text:
                return event
            item[field] = [start, end]
    except (KeyError, ValueError, TypeError, IndexError):
        return event
    payload = dict(event.payload)
    del payload["output"]
    payload[_KEY] = {
        "source_id": str(source.id),
        "page": page,
        "sha256": hashlib.sha256(raw.encode()).hexdigest(),
    }
    return event.model_copy(update={"payload": payload})


def source_id(event: AgentEvent) -> str | None:
    if event.type != EventType.TOOL_COMPLETED or _KEY not in event.payload:
        return None
    return str(event.payload[_KEY]["source_id"])


def unpack_pages(events: list[AgentEvent], sources: dict[str, AgentEvent]) -> list[AgentEvent]:
    views: dict[str, ResultView] = {}
    result: list[AgentEvent] = []
    for event in events:
        key = source_id(event)
        if key is None:
            result.append(event)
            continue
        source = sources.get(key)
        if source is None or source.resolved_conversation_id != event.resolved_conversation_id:
            raise ValueError("Missing or unrelated original tool result.")
        if key not in views:
            views[key] = _view(source)
        payload = dict(event.payload)
        receipt = payload.pop(_KEY)
        page = dict(cast(dict[str, Any], receipt["page"]))
        if "matches" in page:
            page["matches"] = [dict(hit) for hit in page["matches"]]
        for item, field in _bodies(page):
            start, end = item[field]
            item[field] = views[key].text[start:end]
        raw = serialize_result(page)
        if hashlib.sha256(raw.encode()).hexdigest() != receipt["sha256"]:
            raise ValueError("Saved tool page could not be reproduced exactly.")
        payload["output"] = raw
        result.append(event.model_copy(update={"payload": payload}))
    return result
