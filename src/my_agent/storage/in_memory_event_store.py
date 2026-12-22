"""用于测试和临时运行的内存 EventStore."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any
from uuid import UUID

from my_agent.domain.events import (
    AgentEvent,
    EventType,
    SensitivityLevel,
    correlation_field_error,
    default_sensitivity,
)
from my_agent.storage.protocol import ConcurrencyError
from my_agent.storage.result_slices import pack_page, slice_source, source_id, unpack_pages


class InMemoryEventStore:
    """进程内事件存储, 行为与数据库 adapter 保持一致."""

    def __init__(self) -> None:
        self._events: dict[UUID, list[AgentEvent]] = defaultdict(list)
        self._lock = asyncio.Lock()
        self._sources: dict[str, AgentEvent] = {}

    async def append(
        self,
        run_id: UUID,
        event_type: EventType,
        payload: dict[str, Any],
        *,
        expected_sequence: int | None = None,
        conversation_id: UUID | None = None,
        parent_run_id: UUID | None = None,
        parent_event_id: UUID | None = None,
        model_call_id: UUID | None = None,
        approval_id: UUID | None = None,
        artifact_id: str | None = None,
        sensitivity: SensitivityLevel | None = None,
    ) -> AgentEvent:
        """原子地检查期望序号并追加事件."""

        correlation_error = correlation_field_error(
            event_type,
            model_call_id=model_call_id,
            approval_id=approval_id,
            artifact_id=artifact_id,
        )
        if correlation_error is not None:
            raise ConcurrencyError(correlation_error)
        async with self._lock:
            current = len(self._events[run_id])
            if expected_sequence is not None and expected_sequence != current:
                raise ConcurrencyError(
                    f"Run {run_id} expected sequence {expected_sequence}, actual {current}."
                )
            if current and self._events[run_id][-1].type in {
                EventType.RUN_COMPLETED,
                EventType.RUN_FAILED,
                EventType.RUN_CANCELLED,
                EventType.RUN_BUDGET_EXHAUSTED,
            }:
                raise ConcurrencyError(f"Run {run_id} is terminal and cannot accept new events.")
            if current and parent_run_id is not None:
                raise ConcurrencyError("parent_run_id is only valid on the first run event.")
            if parent_run_id is not None and event_type != EventType.RUN_STARTED:
                raise ConcurrencyError("parent_run_id is only valid for run.started.")
            existing_conversation_id = (
                self._events[run_id][0].resolved_conversation_id if current else None
            )
            resolved_conversation_id = conversation_id or existing_conversation_id or run_id
            if (
                existing_conversation_id is not None
                and resolved_conversation_id != existing_conversation_id
            ):
                raise ConcurrencyError(f"Run {run_id} cannot change conversation_id.")
            if parent_run_id is not None and any(
                event.parent_run_id == parent_run_id
                for events in self._events.values()
                for event in events
            ):
                raise ConcurrencyError(f"Parent run {parent_run_id} already has a follow-up.")
            resolved_parent_event_id = self._resolve_parent_event_id(
                run_id,
                current=current,
                parent_run_id=parent_run_id,
                parent_event_id=parent_event_id,
                conversation_id=resolved_conversation_id,
            )
            event = AgentEvent(
                run_id=run_id,
                conversation_id=resolved_conversation_id,
                parent_run_id=parent_run_id,
                parent_event_id=resolved_parent_event_id,
                model_call_id=model_call_id,
                approval_id=approval_id,
                artifact_id=artifact_id,
                sequence=current + 1,
                type=event_type,
                sensitivity=sensitivity or default_sensitivity(event_type),
                payload=payload,
            )
            stored = event
            source = slice_source(event)
            if source:
                run, call_id = source
                original = next(
                    (
                        e
                        for e in self._events.get(run, ())
                        if e.type
                        in {
                            EventType.TOOL_COMPLETED,
                            EventType.TOOL_FAILED,
                            EventType.HUMAN_INPUT_RESUMED,
                        }
                        and e.payload.get("call", {}).get("call_id") == call_id
                    ),
                    None,
                )
                if original:
                    stored = pack_page(event, original)
                    if source_id(stored):
                        self._sources[str(original.id)] = original
            self._events[run_id].append(stored)
            return event

    def _resolve_parent_event_id(
        self,
        run_id: UUID,
        *,
        current: int,
        parent_run_id: UUID | None,
        parent_event_id: UUID | None,
        conversation_id: UUID,
    ) -> UUID | None:
        if current:
            previous = self._events[run_id][-1]
            if parent_event_id is not None and parent_event_id != previous.id:
                raise ConcurrencyError("parent_event_id must reference the previous run event.")
            return previous.id
        if parent_run_id is None:
            if parent_event_id is not None:
                raise ConcurrencyError("A root run cannot have parent_event_id.")
            return None
        parent_events = self._events.get(parent_run_id, [])
        if not parent_events:
            raise ConcurrencyError(f"Parent run {parent_run_id} was not found.")
        parent = parent_events[-1]
        if parent.resolved_conversation_id != conversation_id:
            raise ConcurrencyError("Parent event must belong to the same conversation.")
        if parent_event_id is not None and parent_event_id != parent.id:
            raise ConcurrencyError("parent_event_id must reference the parent run's latest event.")
        return parent.id

    async def load(self, run_id: UUID) -> list[AgentEvent]:
        """返回副本, 防止调用方修改存储内部列表."""

        async with self._lock:
            return unpack_pages(list(self._events.get(run_id, [])), self._sources)

    async def load_after(self, run_id: UUID, sequence: int) -> list[AgentEvent]:
        """只返回游标后的事实, 供可重建投影增量追赶."""

        async with self._lock:
            tail = [event for event in self._events.get(run_id, []) if event.sequence > sequence]
            return unpack_pages(tail, self._sources)

    async def load_latest(self, run_id: UUID) -> AgentEvent | None:
        """读取末事件, 避免只为乐观并发序号重放完整 Run."""

        async with self._lock:
            events = self._events.get(run_id, [])
            return unpack_pages(events[-1:], self._sources)[0] if events else None

    async def load_conversation(self, conversation_id: UUID) -> list[AgentEvent]:
        """返回同一 Conversation 的全部事实; 顺序由投影中的父链接解释。"""

        async with self._lock:
            return unpack_pages(
                [
                    event
                    for events in self._events.values()
                    for event in events
                    if event.resolved_conversation_id == conversation_id
                ],
                self._sources,
            )

    async def load_all(self) -> list[AgentEvent]:
        async with self._lock:
            return unpack_pages(
                [
                    event
                    for run_id in sorted(self._events, key=str)
                    for event in self._events[run_id]
                ],
                self._sources,
            )

    async def close(self) -> None:
        return None
