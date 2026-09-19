"""从 Conversation AgentEvent 投影来源发现、读取和失败状态。"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

from pydantic import ValidationError

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.domain.models import SourceReference, SourceReferenceKind
from my_agent.sources.models import SourceStatus, SourceView
from my_agent.storage.protocol import EventStore

_SOURCE_TOOLS = frozenset({"web_fetch", "web_download", "browser_render"})


class SourceService:
    def __init__(self, event_store: EventStore) -> None:
        self._event_store = event_store

    async def list(
        self, conversation_id: UUID, *, include_restricted: bool = False
    ) -> list[SourceView]:
        events = await self._event_store.load_conversation(conversation_id)
        if not events:
            raise KeyError(f"Conversation {conversation_id} was not found.")
        projected: dict[str, SourceView] = {}
        for event in events:
            if event.sensitivity == SensitivityLevel.RESTRICTED and not include_restricted:
                continue
            if event.type in {EventType.SOURCE_DISCOVERED, EventType.SOURCE_READ}:
                _apply_source_event(projected, event)
            elif event.type == EventType.TOOL_FAILED:
                _apply_read_failure(projected, event)
        return sorted(
            projected.values(),
            key=lambda item: (item.first_observed_at, item.source_id),
        )


def _apply_source_event(projected: dict[str, SourceView], event: AgentEvent) -> None:
    payload = event.payload
    try:
        reference = SourceReference.model_validate(payload)
    except ValidationError:
        return
    source_id = reference.source_id
    if payload.get("source_id") != source_id:
        return
    current = projected.get(source_id)
    status = (
        SourceStatus.DISCOVERED if event.type == EventType.SOURCE_DISCOVERED else SourceStatus.READ
    )
    if current is None:
        projected[source_id] = SourceView(
            source_id=source_id,
            url=reference.url,
            kind=reference.kind,
            status=status,
            tool=str(payload.get("tool", "unknown")),
            call_id=str(payload.get("call_id", "unknown")),
            title=reference.title,
            snippet=reference.snippet,
            rank=reference.rank,
            status_code=reference.status_code,
            first_observed_at=event.occurred_at,
            last_observed_at=event.occurred_at,
            sensitivity=event.sensitivity,
        )
        return
    current.status = status
    current.kind = reference.kind
    current.tool = str(payload.get("tool", current.tool))
    current.call_id = str(payload.get("call_id", current.call_id))
    current.title = reference.title or current.title
    current.snippet = reference.snippet or current.snippet
    current.rank = reference.rank or current.rank
    current.status_code = reference.status_code or current.status_code
    current.failure_type = None
    current.last_observed_at = event.occurred_at
    current.sensitivity = event.sensitivity


def _apply_read_failure(projected: dict[str, SourceView], event: AgentEvent) -> None:
    raw_call = event.payload.get("call")
    if not isinstance(raw_call, dict):
        return
    call = cast(dict[str, Any], raw_call)
    if call.get("name") not in _SOURCE_TOOLS:
        return
    raw_arguments = call.get("arguments")
    if not isinstance(raw_arguments, dict):
        return
    arguments = cast(dict[str, Any], raw_arguments)
    try:
        reference = SourceReference(
            kind=SourceReferenceKind.PAGE_READ,
            url=str(arguments.get("url", "")),
        )
    except ValidationError:
        return
    output = str(event.payload.get("output", ""))
    failure_type = output.partition(":")[0][:100] or "ToolExecutionError"
    current = projected.get(reference.source_id)
    if current is None:
        projected[reference.source_id] = SourceView(
            source_id=reference.source_id,
            url=reference.url,
            kind=reference.kind,
            status=SourceStatus.FAILED,
            tool=str(call["name"]),
            call_id=str(call.get("call_id", "unknown")),
            failure_type=failure_type,
            first_observed_at=event.occurred_at,
            last_observed_at=event.occurred_at,
            sensitivity=event.sensitivity,
        )
        return
    current.status = SourceStatus.FAILED
    current.failure_type = failure_type
    current.last_observed_at = event.occurred_at
    current.sensitivity = event.sensitivity
