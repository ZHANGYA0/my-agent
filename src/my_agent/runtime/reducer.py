"""把不可变事件重放为当前 RunState.

Reducer 是纯函数式投影: 相同事件序列必须得到相同状态. 它不访问网络、数据库或模型,
因此可以独立测试, 也可以在进程重启后用于恢复.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import ConversationItem, RunState, RunStatus, ToolCall


def reduce_events(events: Iterable[AgentEvent], *, run_id: UUID | None = None) -> RunState:
    """按 sequence 顺序应用事件, 得到当前可执行状态."""

    ordered = sorted(events, key=lambda item: item.sequence)
    if not ordered and run_id is None:
        raise ValueError("run_id is required when reducing an empty event stream.")
    state = RunState(run_id=run_id or ordered[0].run_id)

    for event in ordered:
        # payload 是版本化 JSON 数据. reducer 是解释这些历史事实的唯一位置.
        payload = event.payload
        state.last_sequence = event.sequence

        if event.type == EventType.RUN_STARTED:
            state.status = RunStatus.RUNNING
            state.model = str(payload["model"])
            state.instructions = str(payload["instructions"])
            state.items.append(ConversationItem.message("user", str(payload["input"])))
        elif event.type == EventType.TURN_STARTED:
            state.turns += 1
        elif event.type == EventType.MODEL_COMPLETED:
            # 这里只加入 tool_call. 最终文本由 message.completed 单独加入,
            # 这样模型响应和用户可见消息是两个可审计事实.
            for raw_call in payload.get("tool_calls", []):
                state.items.append(ConversationItem.tool_call(ToolCall.model_validate(raw_call)))
        elif event.type == EventType.MESSAGE_COMPLETED:
            content = str(payload["content"])
            state.items.append(ConversationItem.message("assistant", content))
            state.output = content
        elif event.type == EventType.TOOL_APPROVAL_REQUIRED:
            state.pending_tool_call = ToolCall.model_validate(payload["call"])
        elif event.type == EventType.TOOL_APPROVED:
            state.pending_tool_call = None
            state.status = RunStatus.RUNNING
        elif event.type == EventType.TOOL_DENIED:
            call = ToolCall.model_validate(payload["call"])
            # 拒绝也要形成 tool_result, 否则模型下一轮会看到一个没有结果的调用.
            state.items.append(
                ConversationItem.tool_result(
                    call.call_id,
                    call.name,
                    str(payload.get("reason", "Tool execution was denied.")),
                    is_error=True,
                )
            )
            state.pending_tool_call = None
            state.status = RunStatus.RUNNING
        elif event.type in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED}:
            call = ToolCall.model_validate(payload["call"])
            # 成功和失败都进入对话历史, 区别由 is_error 明确表达.
            state.items.append(
                ConversationItem.tool_result(
                    call.call_id,
                    call.name,
                    str(payload["output"]),
                    is_error=event.type == EventType.TOOL_FAILED,
                )
            )
            if state.pending_tool_call and state.pending_tool_call.call_id == call.call_id:
                state.pending_tool_call = None
        elif event.type == EventType.CONTEXT_COMPACTED:
            source = payload["source"]
            start = int(source["item_start"])
            end = int(source["item_end_exclusive"])
            if start < 0 or end > len(state.items) or start >= end:
                raise ValueError(
                    f"Invalid context.compacted range [{start}, {end}) for "
                    f"{len(state.items)} items."
                )
            replacement = ConversationItem.model_validate(payload["replacement"])
            state.items[start:end] = [replacement]
        elif event.type == EventType.RUN_PAUSED:
            state.status = RunStatus.PAUSED
        elif event.type == EventType.RUN_COMPLETED:
            state.status = RunStatus.COMPLETED
        elif event.type == EventType.RUN_FAILED:
            state.status = RunStatus.FAILED
            state.error = str(payload.get("error", "Unknown runtime error."))

    return state


def unresolved_tool_calls(state: RunState) -> list[ToolCall]:
    """找出已有 tool_call 但尚无对应 tool_result 的调用.

    这是崩溃恢复的关键: Runtime 不依赖内存队列, 只需要比较事件投影中的 call_id.
    """
    # 将 state.items 转换为 ToolCall 的集合, 方便后续比较.
    calls = {
        item.call_id: ToolCall(
            call_id=item.call_id or "",
            name=item.name or "",
            arguments=item.arguments or {},
        )
        for item in state.items
        if item.kind == "tool_call"
    }
    resolved = {item.call_id for item in state.items if item.kind == "tool_result" and item.call_id}
    return [call for call_id, call in calls.items() if call_id not in resolved]
