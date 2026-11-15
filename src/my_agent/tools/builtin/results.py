"""读取或搜索同一 Run 已外置工具结果的有界工具。"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections import OrderedDict
from typing import Any, cast
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.runtime.reducer import reduce_conversation
from my_agent.storage.protocol import EventStore
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.result_paging import ResultView, read_page, result_fits, search_page
from my_agent.tools.results import ToolResultChunk, ToolResultStore

_EVENT_REF = re.compile(r"^tool-event://(?P<run>[0-9a-fA-F-]{36})/(?P<call>.+)$")
_STORED_REF = re.compile(r"^tool-result://(?P<run>[0-9a-fA-F-]{36})/[0-9a-f]{64}$")


def _event_owns_stored_ref(event: AgentEvent, ref: str) -> bool:
    """Only executor-captured artifacts and command streams grant result access."""

    if event.type not in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED}:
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
        payload.get("stdout_ref"),
        payload.get("stderr_ref"),
    }


class _ResultAccessor:
    def __init__(self, store: ToolResultStore, event_store: EventStore) -> None:
        self._store = store
        self._event_store = event_store
        self._views: OrderedDict[str, ResultView] = OrderedDict()
        self._view_chars = 0

    async def view(self, ref: str, context: ToolExecutionContext) -> ResultView:
        # Always authorize and verify the immutable source, including cache hits.
        head = await self.read(ref, context, 0, 1)
        if ref in self._views:
            self._views.move_to_end(ref)
            return self._views[ref]
        rest = await self.read(ref, context, 0, head.total_bytes)
        raw = (
            base64.b64decode(rest.content_base64)
            if rest.content_base64 is not None
            else rest.content.encode("utf-8")
        )
        view = await asyncio.to_thread(ResultView.from_text, raw.decode("utf-8", errors="replace"))
        # Concurrent readers can finish building the same view during the await above.
        # Reuse the winner rather than counting one cache entry multiple times.
        if ref in self._views:
            self._views.move_to_end(ref)
            return self._views[ref]
        # Small immutable views are reused. Do not retain giant results indefinitely.
        if len(view.text) <= 2_000_000:
            self._views[ref] = view
            self._view_chars += len(view.text)
            while len(self._views) > 8 or self._view_chars > 2_000_000:
                _, evicted = self._views.popitem(last=False)
                self._view_chars -= len(evicted.text)
        return view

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
                item
                for item in source_events
                if item.type
                in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED, EventType.HUMAN_INPUT_RESUMED}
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
        if (
            event.payload.get("output_format") != "complete-v1"
            and isinstance(envelope, dict)
            and cast(dict[str, Any], envelope).get("truncated") is True
        ):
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
    bounded_output = True

    def __init__(self, store: ToolResultStore, event_store: EventStore) -> None:
        self._accessor = _ResultAccessor(store, event_store)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="tool_result_read",
            description=(
                "Read the readable text of a saved tool result by start_line (1-based) and "
                "limit (maximum lines, default 100). Output budget may return fewer lines "
                "or part of a long line. Continue with the SAME ref and returned cursor; "
                "never calculate offsets yourself. "
                "Search this ref to narrow the range. Byte parameters are legacy raw-result access."
                " total_chars/total_lines describe the saved readable view, not all source pages; "
                "returned_chars counts this page's content in Unicode characters, not bytes."
                " Use cursor OR start_line, never both; when continuing with a received "
                "cursor, omit start_line and change only limit if needed."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "pattern": "^tool-(result|event)://"},
                    "start_line": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 2000},
                    "cursor": {"type": "string", "minLength": 1, "maxLength": 2048},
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
                    "view": {"type": "string"},
                    "start_line": {"type": ["integer", "null"]},
                    "end_line": {"type": ["integer", "null"]},
                    "total_lines": {"type": "integer"},
                    "total_chars": {"type": "integer", "minimum": 0},
                    "returned_chars": {"type": "integer", "minimum": 0},
                    "partial_start_line": {"type": "boolean"},
                    "partial_end_line": {"type": "boolean"},
                    "partial_line": {"type": "boolean"},
                    "next_cursor": {"type": ["string", "null"]},
                    "next_offset_bytes": {"type": ["integer", "null"]},
                    "limited_by": {"type": ["string", "null"]},
                    "guidance": {"type": "string"},
                    "structure_warning": {"type": "string"},
                },
                "required": [
                    "ref",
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

    def validate_arguments(self, arguments: dict[str, Any]) -> None:
        legacy = any(key in arguments for key in ("offset_bytes", "limit_bytes", "tail_bytes"))
        if legacy and any(key in arguments for key in ("start_line", "limit", "cursor")):
            raise ValueError(
                "Do not mix line/cursor and legacy byte parameters. For readable pages, "
                "keep ref and cursor (or start_line) plus limit, and omit byte parameters."
            )
        if "cursor" in arguments and "start_line" in arguments:
            raise ValueError(
                "Use cursor or start_line, not both. To continue, copy the received ref "
                "and cursor, omit start_line, and use limit only for the page size."
            )
        if "tail_bytes" in arguments and "offset_bytes" in arguments:
            raise ValueError(
                "Use tail_bytes or offset_bytes, not both. For a tail read omit offset_bytes."
            )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        self.validate_arguments(arguments)
        fits = context.result_output_fits or result_fits("tool_result_read")
        legacy = any(key in arguments for key in ("offset_bytes", "limit_bytes", "tail_bytes"))
        if not legacy:
            ref = str(arguments["ref"])
            view = await self._accessor.view(ref, context)
            return read_page(
                view,
                ref,
                fits,
                start_line=int(arguments.get("start_line", 1)),
                limit=int(arguments.get("limit", 100)),
                cursor=arguments.get("cursor"),
            )
        ref = str(arguments["ref"])
        limit_bytes = int(arguments.get("tail_bytes", arguments.get("limit_bytes", 4_096)))
        offset_bytes = int(arguments.get("offset_bytes", 0))
        if "tail_bytes" in arguments:
            head = await self._accessor.read(ref, context, 0, 1)
            offset_bytes = max(0, head.total_bytes - limit_bytes)
        result = await self._accessor.read(ref, context, offset_bytes, limit_bytes)
        raw = (
            base64.b64decode(result.content_base64)
            if result.content_base64 is not None
            else result.content.encode("utf-8")
        )

        def build(count: int) -> dict[str, Any]:
            part = raw[:count]
            try:
                content, encoded = part.decode("utf-8"), None
            except UnicodeDecodeError:
                content = part.decode("utf-8", errors="replace")
                encoded = base64.b64encode(part).decode("ascii")
            end = offset_bytes + count
            return {
                "ref": ref,
                "offset_bytes": offset_bytes,
                "returned_bytes": count,
                "total_bytes": result.total_bytes,
                "has_more": end < result.total_bytes,
                "content": content,
                "next_offset_bytes": end if end < result.total_bytes else None,
                **({"content_base64": encoded} if encoded is not None else {}),
            }

        low, high = 0, len(raw)
        while low < high:
            middle = (low + high + 1) // 2
            if fits(build(middle)):
                low = middle
            else:
                high = middle - 1
        if (raw and low == 0) or not fits(build(low)):
            raise ValueError("Output budget cannot hold a raw byte page.")
        return build(low)


class SearchToolResultTool:
    """对单个已保存结果做有界字面搜索, 避免把全文送回模型。"""

    bounded_output = True

    def __init__(self, store: ToolResultStore, event_store: EventStore) -> None:
        self._accessor = _ResultAccessor(store, event_store)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="tool_result_search",
            description=(
                "Find literal text in the readable view of a saved result; return line numbers "
                "and bounded context. Use a hit's read_cursor with tool_result_read. "
                "Continue search with the SAME ref/query and next_cursor when has_more. "
                "An empty partial scan does NOT prove absence. "
                "ASCII letter case is ignored by default; set case_sensitive for exact case. "
                "context_chars is a maximum; dense hits may have less context to fit the budget. "
                "For a wider heading, request one match or use read_cursor."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "pattern": "^tool-(result|event)://"},
                    "query": {"type": "string", "minLength": 1, "maxLength": 200},
                    "case_sensitive": {"type": "boolean", "default": False},
                    "cursor": {"type": "string", "minLength": 1, "maxLength": 2048},
                    "context_chars": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 2048,
                        "description": "Maximum surrounding characters per side; "
                        "may be reduced to fit dense hits.",
                    },
                    "max_scan_chars": {"type": "integer", "minimum": 1, "maximum": 4 * 1024 * 1024},
                    "offset_bytes": {"type": "integer", "minimum": 0},
                    "max_matches": {"type": "integer", "minimum": 1, "maximum": 20},
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "description": "Alias of max_matches for consistency with search tools.",
                    },
                    "context_bytes": {
                        "type": "integer",
                        "minimum": 40,
                        "maximum": 2_048,
                        "default": 400,
                    },
                    "max_scan_bytes": {
                        "type": "integer",
                        "minimum": 32_768,
                        "maximum": 4 * 1024 * 1024,
                        "default": 1024 * 1024,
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
        fits = context.result_output_fits or result_fits("tool_result_search")
        legacy = "offset_bytes" in arguments or "max_scan_bytes" in arguments
        if legacy and any(
            key in arguments for key in ("cursor", "max_scan_chars", "context_chars")
        ):
            raise ValueError("Do not mix readable-view cursor and legacy raw search parameters.")
        if not legacy:
            ref = str(arguments["ref"])
            view = await self._accessor.view(ref, context)
            return search_page(
                view,
                ref,
                str(arguments["query"]),
                fits,
                cursor=arguments.get("cursor"),
                case_sensitive=bool(arguments.get("case_sensitive", False)),
                max_matches=int(arguments.get("max_matches", arguments.get("max_results", 10))),
                context_chars=int(
                    arguments.get("context_chars", arguments.get("context_bytes", 200))
                ),
                max_scan_chars=int(arguments.get("max_scan_chars", 1024 * 1024)),
            )
        result = await self._search_raw(arguments, context)
        # Legacy callers retain exact byte positions, but must also remain one-level bounded.
        while not fits(result) and result["matches"]:
            omitted = result["matches"].pop()
            result["next_offset_bytes"] = omitted["offset_bytes"]
            result["has_more"] = True
        if not fits(result) or (not result["matches"] and result.get("has_more")):
            raise ValueError("Raw search page cannot fit; use readable-view search instead.")
        return result

    async def _search_raw(
        self,
        arguments: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        ref = str(arguments["ref"])
        query = str(arguments["query"])
        query_bytes = query.encode("utf-8")
        case_sensitive = bool(arguments.get("case_sensitive", False))
        search_needle = query_bytes if case_sensitive else query_bytes.lower()
        start = int(arguments.get("offset_bytes", 0))
        max_matches = int(arguments.get("max_matches", arguments.get("max_results", 10)))
        context_bytes = int(arguments.get("context_bytes", 400))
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
                if chunk.content_base64 is not None
                else chunk.content.encode("utf-8")
            )
            search_haystack = haystack if case_sensitive else haystack.lower()
            total_bytes = chunk.total_bytes
            position = 0
            while len(matches) < max_matches:
                found = search_haystack.find(search_needle, position)
                if found < 0:
                    break
                matches.append(
                    {
                        "offset_bytes": cursor + found,
                        "context": haystack[
                            max(0, found - context_bytes) : found + len(query_bytes) + context_bytes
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
