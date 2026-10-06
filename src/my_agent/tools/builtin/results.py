"""读取或搜索同一 Run 已外置工具结果的有界工具。"""

from __future__ import annotations

import base64
import json
import re
from typing import Any, cast
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.runtime.reducer import reduce_conversation
from my_agent.storage.protocol import EventStore
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.results import ToolResultChunk, ToolResultStore

_EVENT_REF = re.compile(r"^tool-event://(?P<run>[0-9a-fA-F-]{36})/(?P<call>.+)$")
_STORED_REF = re.compile(r"^tool-result://(?P<run>[0-9a-fA-F-]{36})/[0-9a-f]{64}$")


def _event_owns_stored_ref(event: AgentEvent, ref: str) -> bool:
    """Only executor-captured artifacts and command streams grant result access."""

    if event.type != EventType.TOOL_COMPLETED:
        return False
    try:
        output = json.loads(str(event.payload.get("output", "")))
    except (TypeError, ValueError):
        return False
    if not isinstance(output, dict):
        return False
    payload = cast(dict[str, Any], output)
    artifact_ids = event.payload.get("artifact_ids", [])
    digest = ref.rsplit("/", 1)[-1]
    if payload.get("result_ref") == ref and f"sha256:{digest}" in artifact_ids:
        return True
    call = event.payload.get("call")
    if not isinstance(call, dict):
        return False
    call_data = cast(dict[str, Any], call)
    return call_data.get("name") in {"run_command", "run_high_risk_command"} and ref in {
        payload.get("stdout_ref"), payload.get("stderr_ref")
    }


class _ResultAccessor:
    def __init__(self, store: ToolResultStore, event_store: EventStore) -> None:
        self._store = store
        self._event_store = event_store

    async def read(
        self, ref: str, context: ToolExecutionContext, offset: int, limit: int
    ) -> ToolResultChunk:
        event_match = _EVENT_REF.fullmatch(ref)
        stored_match = _STORED_REF.fullmatch(ref)
        if event_match is None and stored_match is None:
            raise ValueError("Invalid tool result reference.")
        match = event_match or stored_match
        assert match is not None
        source_run = UUID(match.group("run"))
        if source_run != context.run_id:
            current_events = await self._event_store.load(context.run_id)
            if not current_events:
                raise PermissionError("Current run was not found.")
            conversation_id = current_events[0].resolved_conversation_id
            conversation = reduce_conversation(
                await self._event_store.load_conversation(conversation_id),
                conversation_id=conversation_id,
            )
            current = next((run for run in conversation.runs if run.run_id == context.run_id), None)
            source = next((run for run in conversation.runs if run.run_id == source_run), None)
            if (
                current is None
                or source is None
                or source.undone
                or source.workspace_key != current.workspace_key
                or source.workspace_root != current.workspace_root
            ):
                raise PermissionError("Tool result is outside the active conversation workspace.")
        source_events = await self._event_store.load(source_run)
        if stored_match is not None:
            if not any(_event_owns_stored_ref(event, ref) for event in source_events):
                raise PermissionError("Tool result reference is not owned by its source run.")
            return await self._store.read_text(
                ref, run_id=source_run, offset_bytes=offset, limit_bytes=limit
            )
        assert event_match is not None
        event = next(
            (
                item for item in source_events
                if item.type in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED}
                and isinstance(item.payload.get("call"), dict)
                and item.payload["call"].get("call_id") == event_match.group("call")
            ),
            None,
        )
        if event is None:
            raise FileNotFoundError("Tool result event was not found.")
        output = str(event.payload.get("output", ""))
        try:
            envelope = json.loads(output)
        except (TypeError, ValueError):
            envelope = None
        if isinstance(envelope, dict) and cast(dict[str, Any], envelope).get("truncated") is True:
            stored_ref = cast(dict[str, Any], envelope).get("result_ref")
            # Command output is already a bounded metadata envelope: its stdout/stderr
            # streams have separate immutable refs. Return that envelope so callers can
            # discover the stream refs after an old tool result was cleared.
            if not isinstance(stored_ref, str) and (
                "stdout_ref" in envelope or "stderr_ref" in envelope
            ):
                stored_ref = None
            elif not isinstance(stored_ref, str):
                raise FileNotFoundError("Full tool result capture failed.")
            if stored_ref is not None:
                chunk = await self._store.read_text(
                    stored_ref, run_id=source_run, offset_bytes=offset, limit_bytes=limit
                )
                return chunk.model_copy(update={"ref": ref})
        raw = output.encode("utf-8")
        part = raw[offset : offset + limit]
        try:
            content = part.decode("utf-8")
            content_base64 = None
        except UnicodeDecodeError:
            content = part.decode("utf-8", errors="replace")
            content_base64 = base64.b64encode(part).decode("ascii")
        return ToolResultChunk(
            ref=ref,
            offset_bytes=offset,
            returned_bytes=len(part),
            total_bytes=len(raw),
            has_more=offset + len(part) < len(raw),
            content=content,
            content_base64=content_base64,
        )


class ReadToolResultTool:
    def __init__(self, store: ToolResultStore, event_store: EventStore) -> None:
        self._accessor = _ResultAccessor(store, event_store)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="tool_result_read",
            description=(
                "Read a byte range from an original tool result in this conversation. "
                "If a range splits UTF-8 text, content_base64 preserves its exact bytes."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "pattern": "^tool-(result|event)://"},
                    "offset_bytes": {"type": "integer", "minimum": 0},
                    "limit_bytes": {"type": "integer", "minimum": 1, "maximum": 4096},
                    "tail_bytes": {"type": "integer", "minimum": 1, "maximum": 4096},
                },
                "required": ["ref"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "ref": {"type": "string"},
                    "offset_bytes": {"type": "integer"},
                    "returned_bytes": {"type": "integer"},
                    "total_bytes": {"type": "integer"},
                    "has_more": {"type": "boolean"},
                    "content": {"type": "string"},
                    "content_base64": {"type": "string"},
                },
                "required": [
                    "ref",
                    "offset_bytes",
                    "returned_bytes",
                    "total_bytes",
                    "has_more",
                    "content",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["tool-result:read-conversation"],
            max_concurrency=4,
            max_result_bytes=131_072,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        if "tail_bytes" in arguments and "offset_bytes" in arguments:
            raise ValueError("Use tail_bytes or offset_bytes, not both.")
        ref = str(arguments["ref"])
        limit_bytes = int(arguments.get("tail_bytes", arguments.get("limit_bytes", 4_096)))
        offset_bytes = int(arguments.get("offset_bytes", 0))
        if "tail_bytes" in arguments:
            head = await self._accessor.read(ref, context, 0, 1)
            offset_bytes = max(0, head.total_bytes - limit_bytes)
        result = await self._accessor.read(ref, context, offset_bytes, limit_bytes)
        return result.model_dump(mode="json", exclude_none=True)


class SearchToolResultTool:
    """对单个已保存结果做有界字面搜索, 避免把全文送回模型。"""

    def __init__(self, store: ToolResultStore, event_store: EventStore) -> None:
        self._accessor = _ResultAccessor(store, event_store)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="tool_result_search",
            description="Find literal text in a stored tool result and return bounded matches.",
            input_schema={
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "pattern": "^tool-(result|event)://"},
                    "query": {"type": "string", "minLength": 1, "maxLength": 200},
                    "offset_bytes": {"type": "integer", "minimum": 0},
                    "max_matches": {"type": "integer", "minimum": 1, "maximum": 20},
                    "max_scan_bytes": {
                        "type": "integer", "minimum": 32_768,
                        "maximum": 4 * 1024 * 1024, "default": 1024 * 1024,
                    },
                },
                "required": ["ref", "query"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["tool-result:read-conversation"],
            max_concurrency=4,
            max_result_bytes=65_536,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        ref = str(arguments["ref"])
        query = str(arguments["query"])
        query_bytes = query.encode("utf-8")
        start = int(arguments.get("offset_bytes", 0))
        max_matches = int(arguments.get("max_matches", 10))
        max_scan_bytes = int(arguments.get("max_scan_bytes", 1024 * 1024))
        matches: list[dict[str, Any]] = []
        cursor = start
        total_bytes = 0
        scanned_bytes = 0
        # 先用存储端的归属校验读取。每页有上限, 搜索结果也有上限。
        while len(matches) < max_matches and scanned_bytes < max_scan_bytes:
            chunk = await self._accessor.read(
                ref, context, cursor, min(32_768, max_scan_bytes - scanned_bytes)
            )
            scanned_bytes += chunk.returned_bytes
            haystack = (
                base64.b64decode(chunk.content_base64)
                if chunk.content_base64 is not None else chunk.content.encode("utf-8")
            )
            total_bytes = chunk.total_bytes
            position = 0
            while len(matches) < max_matches:
                found = haystack.find(query_bytes, position)
                if found < 0:
                    break
                matches.append(
                    {
                        "offset_bytes": cursor + found,
                        "context": haystack[
                            max(0, found - 80) : found + len(query_bytes) + 80
                        ].decode("utf-8", errors="replace"),
                    }
                )
                position = found + len(query_bytes)
                if len(matches) >= max_matches:
                    cursor += position
                    break
            if len(matches) >= max_matches:
                break
            if not chunk.has_more or chunk.returned_bytes == 0:
                cursor = chunk.total_bytes
                break
            # 小幅重叠, 避免恰好跨页的匹配丢失。
            cursor += max(1, chunk.returned_bytes - len(query_bytes) + 1)
        return {
            "ref": ref,
            "query": query,
            "matches": matches,
            "next_offset_bytes": cursor if cursor < total_bytes else None,
            "total_bytes": total_bytes,
            "scanned_bytes": scanned_bytes,
        }
