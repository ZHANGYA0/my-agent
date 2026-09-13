"""AgentEvent 流的结构不变量。

校验只依赖领域事件, 不读取数据库或调用外部系统。旧 schema 可以缺少新增信封字段;
一旦事件声明为 v3, 就必须满足完整因果链。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from itertools import pairwise
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType


class EventStreamInvariantError(ValueError):
    """持久事实无法形成合法、可确定重放的事件流。"""


def validate_run_events(events: Iterable[AgentEvent]) -> list[AgentEvent]:
    """校验单 Run 的顺序、生命周期和 v3 因果链接, 并返回有序副本。"""

    ordered = sorted(events, key=lambda event: event.sequence)
    if not ordered:
        return ordered
    run_id = ordered[0].run_id
    conversation_id = ordered[0].resolved_conversation_id
    if any(event.run_id != run_id for event in ordered):
        raise EventStreamInvariantError("Run event stream contains more than one run_id.")
    if any(event.resolved_conversation_id != conversation_id for event in ordered):
        raise EventStreamInvariantError("Run cannot change conversation_id.")
    expected_sequences = list(range(1, len(ordered) + 1))
    if [event.sequence for event in ordered] != expected_sequences:
        raise EventStreamInvariantError("Run event sequences must be contiguous from 1.")
    if ordered[0].type != EventType.RUN_STARTED:
        raise EventStreamInvariantError("Run must start with run.started.")
    if sum(event.type == EventType.RUN_STARTED for event in ordered) != 1:
        raise EventStreamInvariantError("Run must contain exactly one run.started event.")
    if any(event.parent_run_id is not None for event in ordered[1:]):
        raise EventStreamInvariantError("parent_run_id is only valid on the first run event.")
    if len({event.id for event in ordered}) != len(ordered):
        raise EventStreamInvariantError("Run event ids must be unique.")

    first = ordered[0]
    if first.schema_version >= 3:
        if first.parent_run_id is None and first.parent_event_id is not None:
            raise EventStreamInvariantError("A root run cannot have parent_event_id.")
        if first.parent_run_id is not None and first.parent_event_id is None:
            raise EventStreamInvariantError("A follow-up run must link its parent event.")
    for previous, current in pairwise(ordered):
        if current.schema_version >= 3 and current.parent_event_id != previous.id:
            raise EventStreamInvariantError(
                f"Event sequence {current.sequence} must reference sequence "
                f"{previous.sequence} as parent."
            )

    terminal_types = {EventType.RUN_COMPLETED, EventType.RUN_FAILED}
    terminal_positions = [
        index for index, event in enumerate(ordered) if event.type in terminal_types
    ]
    if terminal_positions and terminal_positions != [len(ordered) - 1]:
        raise EventStreamInvariantError("Run terminal event must occur once and be last.")
    return ordered


def validate_conversation_events(events: Iterable[AgentEvent]) -> list[AgentEvent]:
    """校验 Conversation 内 Run 级因果链接, 返回输入事件副本。"""

    copied = list(events)
    by_run: dict[UUID, list[AgentEvent]] = defaultdict(list)
    for event in copied:
        by_run[event.run_id].append(event)
    if len({event.id for event in copied}) != len(copied):
        raise EventStreamInvariantError("Conversation event ids must be unique.")
    ordered_by_run = {
        run_id: validate_run_events(run_events) for run_id, run_events in by_run.items()
    }
    starts = [run_events[0] for run_events in ordered_by_run.values() if run_events]
    child_counts = Counter(start.parent_run_id for start in starts if start.parent_run_id)
    if any(count > 1 for count in child_counts.values()):
        raise EventStreamInvariantError("Conversation cannot branch from one parent run.")
    for start in starts:
        if start.parent_run_id is None or start.schema_version < 3:
            continue
        parent_events = ordered_by_run.get(start.parent_run_id)
        if not parent_events:
            raise EventStreamInvariantError("Follow-up references a missing parent run.")
        if start.parent_event_id != parent_events[-1].id:
            raise EventStreamInvariantError(
                "Follow-up parent_event_id must reference the parent run's latest event."
            )
    return copied
