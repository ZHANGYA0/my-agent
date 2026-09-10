"""用于测试和临时运行的内存 EventStore."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType
from my_agent.storage.protocol import ConcurrencyError


class InMemoryEventStore:
    """进程内事件存储, 行为与数据库 adapter 保持一致."""

    def __init__(self) -> None:
        self._events: dict[UUID, list[AgentEvent]] = defaultdict(list)
        self._lock = asyncio.Lock()

    async def append(
        self,
        run_id: UUID,
        event_type: EventType,
        payload: dict[str, Any],
        *,
        expected_sequence: int | None = None,
        conversation_id: UUID | None = None,
        parent_run_id: UUID | None = None,
    ) -> AgentEvent:
        """原子地检查期望序号并追加事件."""

        async with self._lock:
            current = len(self._events[run_id])
            if expected_sequence is not None and expected_sequence != current:
                raise ConcurrencyError(
                    f"Run {run_id} expected sequence {expected_sequence}, actual {current}."
                )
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
            event = AgentEvent(
                run_id=run_id,
                conversation_id=resolved_conversation_id,
                parent_run_id=parent_run_id,
                sequence=current + 1,
                type=event_type,
                payload=payload,
            )
            self._events[run_id].append(event)
            return event

    async def load(self, run_id: UUID) -> list[AgentEvent]:
        """返回副本, 防止调用方修改存储内部列表."""

        async with self._lock:
            return list(self._events.get(run_id, []))

    async def load_conversation(self, conversation_id: UUID) -> list[AgentEvent]:
        """返回同一 Conversation 的全部事实; 顺序由投影中的父链接解释。"""

        async with self._lock:
            return [
                event
                for events in self._events.values()
                for event in events
                if event.resolved_conversation_id == conversation_id
            ]

    async def close(self) -> None:
        return None
