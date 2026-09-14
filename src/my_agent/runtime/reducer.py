"""把不可变事件重放为当前 RunState.

Reducer 是纯函数式投影: 相同事件序列必须得到相同状态. 它不访问网络、数据库或模型,
因此可以独立测试, 也可以在进程重启后用于恢复.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal
from typing import cast
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType, legacy_correlation_id
from my_agent.domain.models import (
    ActionPreview,
    ConversationItem,
    ConversationMessage,
    ConversationProjection,
    ConversationRun,
    ModelCapabilities,
    RunBudget,
    RunState,
    RunStatus,
    SteeringRequest,
    TokenUsage,
    ToolCall,
)
from my_agent.runtime.invariants import validate_conversation_events, validate_run_events


def reduce_events(events: Iterable[AgentEvent], *, run_id: UUID | None = None) -> RunState:
    """按 sequence 顺序应用事件, 得到当前可执行状态."""

    ordered = validate_run_events(events)
    if not ordered and run_id is None:
        raise ValueError("run_id is required when reducing an empty event stream.")
    state = RunState(
        run_id=run_id or ordered[0].run_id,
        conversation_id=(ordered[0].resolved_conversation_id if ordered else run_id),
    )

    for event in ordered:
        apply_run_event(state, event)

    return state


def apply_run_event(state: RunState, event: AgentEvent) -> None:
    """把一条新事实增量应用到投影; 丢失游标时调用方可用 reduce_events 重建。"""

    if event.run_id != state.run_id:
        raise ValueError(f"Event {event.id} does not belong to run {state.run_id}.")
    if event.sequence != state.last_sequence + 1:
        raise ValueError(
            f"Projection expected sequence {state.last_sequence + 1}, got {event.sequence}."
        )
    payload = event.payload
    state.last_sequence = event.sequence

    if event.type == EventType.RUN_STARTED:
        state.status = RunStatus.RUNNING
        state.conversation_id = event.resolved_conversation_id
        state.parent_run_id = event.parent_run_id
        state.operation = str(payload.get("operation", "start"))
        if payload.get("retry_of_run_id") is not None:
            state.retry_of_run_id = UUID(str(payload["retry_of_run_id"]))
        if payload.get("undo_of_run_id") is not None:
            state.undo_of_run_id = UUID(str(payload["undo_of_run_id"]))
        state.model = str(payload["model"])
        state.instructions = str(payload["instructions"])
        raw_capabilities = payload.get("model_capabilities")
        if isinstance(raw_capabilities, dict):
            state.model_capabilities = ModelCapabilities.model_validate(raw_capabilities)
        raw_budget = payload.get("budget")
        if isinstance(raw_budget, dict):
            state.budget = RunBudget.model_validate(raw_budget)
        if state.operation not in {"undo", "authorization_revoke", "eval_record"}:
            state.items.append(ConversationItem.message("user", str(payload["input"])))
    elif event.type == EventType.TURN_STARTED:
        state.turns += 1
    elif event.type == EventType.MODEL_STARTED:
        state.pending_model_call_id = event.model_call_id or legacy_correlation_id(
            "model_call", event.id
        )
    elif event.type == EventType.MODEL_COMPLETED:
        for raw_call in payload.get("tool_calls", []):
            state.items.append(ConversationItem.tool_call(ToolCall.model_validate(raw_call)))
        usage = TokenUsage.model_validate(payload.get("usage", {}))
        state.usage.input_tokens += usage.input_tokens
        state.usage.output_tokens += usage.output_tokens
        state.usage.total_tokens += usage.total_tokens or (usage.input_tokens + usage.output_tokens)
        state.estimated_cost_usd += Decimal(str(payload.get("estimated_cost_usd", "0")))
        state.pending_model_call_id = None
    elif event.type == EventType.MODEL_FAILED:
        state.pending_model_call_id = None
    elif event.type in {EventType.MODEL_ROUTE_SELECTED, EventType.MODEL_FALLBACK}:
        state.model_route_id = str(payload["route_id"])
        state.model_route_provider = str(payload["provider"])
        state.model_route_model = str(payload["model"])
        if event.type == EventType.MODEL_FALLBACK:
            state.model_fallback_count += 1
    elif event.type == EventType.MESSAGE_COMPLETED:
        content = str(payload["content"])
        state.items.append(ConversationItem.message("assistant", content))
        state.output = content
    elif event.type == EventType.MESSAGE_DELTA:
        state.partial_output += str(payload.get("delta", ""))
    elif event.type == EventType.STEERING_REQUESTED:
        state.pending_steering.append(
            SteeringRequest(request_event_id=event.id, content=str(payload["input"]))
        )
    elif event.type == EventType.STEERING_APPLIED:
        applied_ids = {UUID(str(value)) for value in payload["request_event_ids"]}
        remaining: list[SteeringRequest] = []
        for request in state.pending_steering:
            if request.request_event_id in applied_ids:
                state.items.append(ConversationItem.message("user", request.content))
            else:
                remaining.append(request)
        state.pending_steering = remaining
    elif event.type == EventType.RUN_RETRY_STARTED:
        state.retry_of_run_id = UUID(str(payload["source_run_id"]))
    elif event.type == EventType.CONVERSATION_UNDO_APPLIED:
        state.undo_of_run_id = UUID(str(payload["target_run_id"]))
    elif event.type == EventType.TOOL_APPROVAL_REQUIRED:
        state.pending_tool_call = ToolCall.model_validate(payload["call"])
        state.pending_approval_id = event.approval_id or legacy_correlation_id("approval", event.id)
        state.pending_approval_stage = str(payload.get("stage", "approval"))  # type: ignore[assignment]
        raw_preview = payload.get("preview")
        state.pending_action_preview = (
            ActionPreview.model_validate(raw_preview) if isinstance(raw_preview, dict) else None
        )
    elif event.type == EventType.TOOL_APPROVED:
        state.pending_tool_call = None
        state.pending_approval_id = None
        state.pending_approval_stage = None
        state.pending_action_preview = None
        state.status = RunStatus.RUNNING
    elif event.type == EventType.TOOL_DENIED:
        call = ToolCall.model_validate(payload["call"])
        state.items.append(
            ConversationItem.tool_result(
                call.call_id,
                call.name,
                str(payload.get("reason", "Tool execution was denied.")),
                is_error=True,
            )
        )
        state.pending_tool_call = None
        state.pending_approval_id = None
        state.pending_approval_stage = None
        state.pending_action_preview = None
        state.status = RunStatus.RUNNING
    elif event.type in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED}:
        call = ToolCall.model_validate(payload["call"])
        raw_contract = payload.get("contract")
        contract = cast(dict[str, object], raw_contract) if isinstance(raw_contract, dict) else {}
        side_effect_type = contract.get("side_effect_type")
        trust = (
            "untrusted_external"
            if event.type == EventType.TOOL_COMPLETED
            and side_effect_type in {"network_read", "network_write", "browser", "mcp"}
            else "original"
        )
        state.items.append(
            ConversationItem.tool_result(
                call.call_id,
                call.name,
                str(payload["output"]),
                is_error=event.type == EventType.TOOL_FAILED,
                context_trust=trust,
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
                f"Invalid context.compacted range [{start}, {end}) for {len(state.items)} items."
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
    elif event.type == EventType.RUN_BUDGET_EXHAUSTED:
        state.status = RunStatus.FAILED
        state.error = f"Run budget exhausted: {payload.get('dimension', 'unknown')}."
        state.pending_model_call_id = None
        state.pending_tool_call = None
        state.pending_approval_id = None
        state.pending_approval_stage = None
        state.pending_action_preview = None
    elif event.type == EventType.RUN_CANCELLED:
        state.status = RunStatus.CANCELLED
        state.pending_model_call_id = None
        state.pending_tool_call = None
        state.pending_approval_id = None
        state.pending_approval_stage = None
        state.pending_action_preview = None


def reduce_conversation(
    events: Iterable[AgentEvent], *, conversation_id: UUID | None = None
) -> ConversationProjection:
    """从多个 Run 的原始事件重建顺序会话投影。

    会话顺序只由 run.started 上的 parent_run_id 定义, 不依赖数据库返回顺序或
    occurred_at 时钟。上下文消息只取原始用户输入和已完成助手消息, 故不会把
    context.compacted 的摘要再次当作下一轮事实。
    """

    all_events = validate_conversation_events(events)
    if not all_events and conversation_id is None:
        raise ValueError("conversation_id is required when reducing an empty event stream.")
    resolved_id = conversation_id or all_events[0].resolved_conversation_id
    if any(event.resolved_conversation_id != resolved_id for event in all_events):
        raise ValueError("Conversation events contain more than one conversation_id.")

    by_run: dict[UUID, list[AgentEvent]] = defaultdict(list)
    for event in all_events:
        by_run[event.run_id].append(event)
    if not by_run:
        return ConversationProjection(conversation_id=resolved_id)

    starts: dict[UUID, AgentEvent] = {}
    for current_run_id, run_events in by_run.items():
        ordered = sorted(run_events, key=lambda item: item.sequence)
        if ordered[0].type != EventType.RUN_STARTED:
            raise ValueError(f"Run {current_run_id} does not start with run.started.")
        starts[current_run_id] = ordered[0]

    roots = [run_id for run_id, start in starts.items() if start.parent_run_id is None]
    if len(roots) != 1:
        raise ValueError(f"Conversation must have exactly one root run; found {len(roots)}.")
    child_by_parent: dict[UUID, UUID] = {}
    for run_id, start in starts.items():
        parent_run_id = start.parent_run_id
        if parent_run_id is None:
            continue
        if parent_run_id not in starts:
            raise ValueError(f"Run {run_id} references missing parent run {parent_run_id}.")
        if parent_run_id in child_by_parent:
            raise ValueError(f"Conversation branches from parent run {parent_run_id}.")
        child_by_parent[parent_run_id] = run_id

    ordered_run_ids: list[UUID] = []
    current: UUID | None = roots[0]
    while current is not None:
        if current in ordered_run_ids:
            raise ValueError("Conversation run chain contains a cycle.")
        ordered_run_ids.append(current)
        current = child_by_parent.get(current)
    if len(ordered_run_ids) != len(starts):
        raise ValueError("Conversation run chain is disconnected.")

    projection = ConversationProjection(conversation_id=resolved_id)
    undone_run_ids = {
        UUID(str(event.payload["target_run_id"]))
        for event in all_events
        if event.type == EventType.CONVERSATION_UNDO_APPLIED
    }
    projection.undone_run_ids = [run_id for run_id in ordered_run_ids if run_id in undone_run_ids]
    for current_run_id in ordered_run_ids:
        run_events = sorted(by_run[current_run_id], key=lambda item: item.sequence)
        state = reduce_events(run_events, run_id=current_run_id)
        start = starts[current_run_id]
        projection.runs.append(
            ConversationRun(
                run_id=current_run_id,
                parent_run_id=start.parent_run_id,
                operation=state.operation,
                retry_of_run_id=state.retry_of_run_id,
                undo_of_run_id=state.undo_of_run_id,
                undone=current_run_id in undone_run_ids,
                status=state.status,
                model=state.model,
                model_capabilities=state.model_capabilities,
                budget=state.budget,
                model_route_id=state.model_route_id,
                model_route_provider=state.model_route_provider,
                model_route_model=state.model_route_model,
                model_fallback_count=state.model_fallback_count,
                output=state.output,
                error=state.error,
            )
        )
        if (
            state.operation in {"undo", "authorization_revoke", "eval_record"}
            or current_run_id in undone_run_ids
        ):
            continue
        projection.messages.append(
            ConversationMessage(
                event_id=start.id,
                run_id=current_run_id,
                role="user",
                content=str(start.payload["input"]),
                occurred_at=start.occurred_at,
            )
        )
        for event in run_events:
            if event.type == EventType.MESSAGE_COMPLETED:
                raw_role = str(event.payload.get("role", "assistant"))
                if raw_role not in {"user", "assistant"}:
                    continue
                role = "user" if raw_role == "user" else "assistant"
                projection.messages.append(
                    ConversationMessage(
                        event_id=event.id,
                        run_id=current_run_id,
                        role=role,
                        content=str(event.payload["content"]),
                        occurred_at=event.occurred_at,
                    )
                )
            elif event.type == EventType.STEERING_APPLIED:
                requested = {
                    candidate.id: candidate
                    for candidate in run_events
                    if candidate.type == EventType.STEERING_REQUESTED
                }
                for raw_request_id in event.payload["request_event_ids"]:
                    request = requested[UUID(str(raw_request_id))]
                    projection.messages.append(
                        ConversationMessage(
                            event_id=request.id,
                            run_id=current_run_id,
                            role="user",
                            content=str(request.payload["input"]),
                            occurred_at=event.occurred_at,
                        )
                    )
    return projection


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
