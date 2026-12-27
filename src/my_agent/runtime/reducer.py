"""把不可变事件重放为当前 RunState 或 ConversationProjection。

这是理解事件驱动设计的第二个核心文件:

* ``reduce_run`` 处理单个 Run, 回答“这次运行目前进行到哪里”;
* ``apply_run_event`` 定义每一种事件如何改变 RunState;
* ``reduce_conversation`` 处理多个 Run, 回答“整段会话有哪些可见消息和控制操作”;
* ``unresolved_tool_calls`` 比较工具请求与结果, 帮助 Runtime 在崩溃后继续执行。

Reducer 是纯函数式投影: 相同事件序列必须得到相同状态。它不访问网络、数据库或模型,
因此可以独立测试, 也可以在进程重启后用于恢复。若这里与 Runtime 各自维护一套状态规则,
两者迟早会不一致, 所以 Runtime 每次判断前都应以事件重放结果为准。
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from my_agent.domain.events import (
    CONTROL_RUN_OPERATIONS,
    AgentEvent,
    EventType,
    legacy_correlation_id,
)
from my_agent.domain.models import (
    REFERENCE_TOOLS,
    ActionPreview,
    ConversationMessage,
    ConversationProjection,
    ConversationRunProjection,
    ConversationToolGrant,
    ModelInputItem,
    ModelProviderCapabilities,
    RiskLevel,
    RunBudget,
    RunState,
    RunStatus,
    SessionPermission,
    SessionPermissionLevel,
    SteeringRequest,
    TokenUsage,
    ToolCall,
)
from my_agent.domain.planning import (
    PlanningPolicy,
    PlanSnapshot,
    PlanUpdate,
    canonical_json,
    check_transition,
)
from my_agent.runtime.invariants import validate_conversation_events, validate_run_events
from my_agent.runtime.output_recovery import join_continuation


def _ordered_run_ids(starts: dict[UUID, AgentEvent]) -> list[UUID]:
    roots = [run_id for run_id, start in starts.items() if start.parent_run_id is None]
    if len(roots) != 1:
        raise ValueError(f"Conversation must have exactly one root run; found {len(roots)}.")
    child_by_parent: dict[UUID, UUID] = {}
    # 当前会话模型是一条线性链而不是树; 同一父 Run 出现两个子 Run 会造成“下一条消息”
    # 不唯一, 因此直接拒绝分叉。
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
    seen: set[UUID] = set()
    while current is not None:
        if current in seen:
            raise ValueError("Conversation run chain contains a cycle.")
        seen.add(current)
        ordered_run_ids.append(current)
        current = child_by_parent.get(current)
    if len(ordered_run_ids) != len(starts):
        raise ValueError("Conversation run chain is disconnected.")

    return ordered_run_ids


def reduce_permissions(
    events: Iterable[AgentEvent],
) -> tuple[SessionPermission | None, list[ConversationToolGrant]]:
    """Replay user choices in causal order even if storage timestamps tie."""
    changes: dict[UUID, list[AgentEvent]] = defaultdict(list)
    starts: dict[UUID, AgentEvent] = {}
    for event in events:
        if event.type == EventType.RUN_STARTED:
            starts[event.run_id] = event
        elif event.type in {
            EventType.SESSION_PERMISSION_SET,
            EventType.AUTHORIZATION_GRANTED,
            EventType.AUTHORIZATION_REVOKED,
        }:
            changes[event.run_id].append(event)
    if not changes:
        return None, []
    ordered = (
        event
        for run_id in _ordered_run_ids(starts)
        for event in sorted(changes.get(run_id, []), key=lambda item: item.sequence)
    )
    permission = None
    active: dict[UUID, ConversationToolGrant] = {}
    for event in ordered:
        if event.type == EventType.SESSION_PERMISSION_SET:
            if event.payload.get("source") != "user":
                raise ValueError("Session permission requires a user decision.")
            permission = SessionPermission(
                level=SessionPermissionLevel(event.payload["level"]), event_id=event.id
            )
            # A level selection replaces earlier per-tool exceptions, including on reset.
            active.clear()
        elif event.type == EventType.AUTHORIZATION_GRANTED:
            active[event.id] = ConversationToolGrant(
                grant_event_id=event.id,
                tool_name=str(event.payload["tool_name"]),
                tool_version=str(event.payload["tool_version"]),
                risk_level=RiskLevel(str(event.payload["risk_level"])),
                resource_scopes=sorted(
                    str(value) for value in event.payload.get("resource_scopes", [])
                ),
            )
        elif event.type == EventType.AUTHORIZATION_REVOKED:
            active.pop(UUID(str(event.payload["grant_event_id"])), None)
    return permission, list(active.values())


def reduce_authorizations(events: Iterable[AgentEvent]) -> list[ConversationToolGrant]:
    return reduce_permissions(events)[1]


def reduce_run(events: Iterable[AgentEvent], *, run_id: UUID | None = None) -> RunState:
    """按 sequence 顺序应用单 Run 事件, 得到当前可执行状态。

    ``validate_run_events`` 先检查事件归属、连续序号、因果链和终态约束; 之后从空 RunState
    开始逐条调用 ``apply_run_event``。这里没有数据库查询, 因此调用方必须先提供完整事件流。
    """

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


def _add_compaction_usage(state: RunState, payload: dict[str, Any]) -> None:
    raw = payload.get("usage")
    if not isinstance(raw, dict):
        return
    usage = TokenUsage.model_validate(raw)
    state.usage.input_tokens += usage.input_tokens
    state.usage.output_tokens += usage.output_tokens
    state.usage.total_tokens += usage.total_tokens or (usage.input_tokens + usage.output_tokens)


def apply_run_event(state: RunState, event: AgentEvent) -> None:
    """把一条新事实增量应用到投影。

    该函数原地修改传入的 RunState, 适合 Runtime 已有投影时应用新事件; 若游标丢失, 则应
    重新调用 ``reduce_run`` 全量重建。下面的分支可以按四组理解:

    1. Run/Turn/Model 生命周期和预算累计;
    2. 文本、Steering 与模型路由;
    3. 工具审批、执行结果和上下文压缩;
    4. 完成、失败、预算耗尽、取消等终态清理。
    """

    if event.run_id != state.run_id:
        raise ValueError(f"Event {event.id} does not belong to run {state.run_id}.")
    if event.sequence != state.last_sequence + 1:
        raise ValueError(
            f"Projection expected sequence {state.last_sequence + 1}, got {event.sequence}."
        )
    payload = event.payload
    state.last_sequence = event.sequence

    if event.type == EventType.RUN_STARTED:
        # run.started 是恢复所需的“创世事件”: 输入、模型、指令、能力和预算都从这里装载。
        # 控制 Run(undo 等)没有普通用户消息, 因此不会把空 input 放进模型上下文。
        state.status = RunStatus.RUNNING
        if payload.get("task_planning_policy") is not None:
            state.task_planning_policy = PlanningPolicy.model_validate(
                payload["task_planning_policy"]
            )
        state.conversation_id = event.resolved_conversation_id
        state.parent_run_id = event.parent_run_id
        state.operation = str(payload.get("operation", "start"))
        if payload.get("retry_of_run_id") is not None:
            state.retry_of_run_id = UUID(str(payload["retry_of_run_id"]))
        if payload.get("undo_of_run_id") is not None:
            state.undo_of_run_id = UUID(str(payload["undo_of_run_id"]))
        state.model = str(payload["model"])
        state.instructions = str(payload["instructions"])
        state.workspace_path = str(payload.get("workspace_path", "."))
        state.workspace_key = str(payload.get("workspace_key", ""))
        state.workspace_root = str(payload.get("workspace_root", ""))
        raw_capabilities = payload.get("model_capabilities")
        if isinstance(raw_capabilities, dict):
            state.model_capabilities = ModelProviderCapabilities.model_validate(raw_capabilities)
        raw_budget = payload.get("budget")
        if isinstance(raw_budget, dict):
            raw_budget = cast(dict[str, Any], raw_budget)
            state.budget = RunBudget.model_validate(
                {
                    **raw_budget,
                    "repetition_policy_version": raw_budget.get(
                        "repetition_policy_version", "legacy"
                    ),
                }
            )
        if state.operation not in CONTROL_RUN_OPERATIONS:
            state.items.append(ModelInputItem.message("user", str(payload["input"])))
    elif event.type == EventType.PLAN_UPDATED:
        if state.task_planning_policy is None:
            raise ValueError("Plan update requires a Run-start planning policy.")
        update = PlanUpdate.model_validate(payload["update"])
        arguments = payload["call"]["arguments"]
        if PlanUpdate.model_validate(arguments) != update or hashlib.sha256(
            canonical_json(arguments).encode()
        ).hexdigest() != payload.get("arguments_sha256"):
            raise ValueError("Plan event does not match its source call arguments.")
        current_revision = state.plan.revision if state.plan else 0
        if update.expected_revision != current_revision:
            raise ValueError("Plan event was committed against a stale revision.")
        check_transition(state.plan, update)
        snapshot = PlanSnapshot.model_validate(payload["plan"])
        if (
            snapshot.revision != current_revision + 1
            or snapshot.updated_sequence != event.sequence
            or snapshot.objective != update.objective
            or snapshot.steps != update.steps
        ):
            raise ValueError("Plan snapshot does not match its committed update.")
        state.plan = snapshot
    elif event.type == EventType.TURN_STARTED:
        state.turns += 1
    elif event.type == EventType.MODEL_STARTED:
        if state.execution_phase == "summary_only":
            state.summary_attempts += 1
        state.pending_model_call_id = event.model_call_id or legacy_correlation_id(
            "model_call", event.id
        )
    elif event.type == EventType.MODEL_COMPLETED:
        # 模型响应里的推理内容和工具调用先进入 items, 下一轮 Runtime 会把尚无
        # tool_result 的调用识别为 unresolved; Token 与费用则累计到整个 Run 的预算视图。
        # DeepSeek 等 thinking 模式要求后续请求原样回传 reasoning, 因此必须排在 tool_call 之前.
        output_limit = payload.get("stop_reason") == "output_limit"
        reasoning = payload.get("reasoning")
        if not output_limit and isinstance(reasoning, str) and reasoning:
            raw_reasoning_id = payload.get("reasoning_id")
            state.items.append(
                ModelInputItem.reasoning(
                    reasoning,
                    item_id=(raw_reasoning_id if isinstance(raw_reasoning_id, str) else None),
                )
            )
        raw_calls = cast(list[Any], payload.get("tool_calls", []))
        public_text = payload.get("final_text")
        if output_limit:
            previous = state.output_continuation_text
            state.output_continuation_text = join_continuation(
                previous, public_text if isinstance(public_text, str) else ""
            )
            progressed = bool(state.output_continuation_text[len(previous) :].strip())
            state.output_limit_no_progress = 0 if progressed else state.output_limit_no_progress + 1
            state.output_limit_calls += 1
            state.output_continuation_pending = True
            # Keep one accumulated fragment and one nudge, rather than an ever-growing
            # trail of synthetic user turns. Both are reconstructed from this event.
            state.items = [item for item in state.items if not item.output_continuation]
            if state.output_continuation_text:
                state.items.append(
                    ModelInputItem.message(
                        "assistant",
                        state.output_continuation_text,
                        phase="commentary",
                    ).model_copy(update={"output_continuation": True})
                )
            state.items.append(
                ModelInputItem.message(
                    "user",
                    str(payload["continuation_prompt"]),
                ).model_copy(update={"output_continuation": True})
            )
            raw_calls = []  # Never project incomplete calls as executable work.
        else:
            state.output_continuation_pending = False
            state.output_limit_no_progress = 0
            if raw_calls and state.output_continuation_text:
                state.items = [item for item in state.items if not item.output_continuation]
                state.output_continuation_text = ""
        if raw_calls and isinstance(public_text, str) and public_text.strip():
            # A tool-using response may also contain a public observation or plan.
            # Keep it for subsequent turns/recovery, without marking the run done
            # or duplicating the final MESSAGE_COMPLETED message.
            state.items.append(ModelInputItem.message("assistant", public_text, phase="commentary"))
        for raw_call in raw_calls:
            state.items.append(ModelInputItem.tool_call(ToolCall.model_validate(raw_call)))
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
        # MESSAGE_DELTA 只用于流式展示和校验; 真正进入后续上下文的是完成后的整条消息。
        content = str(payload["content"])
        state.items = [item for item in state.items if not item.output_continuation]
        state.output_continuation_text = ""
        state.output_continuation_pending = False
        state.items.append(ModelInputItem.message("assistant", content))
        state.output = content
    elif event.type == EventType.MESSAGE_DELTA:
        if payload.get("kind") != "reasoning":
            state.partial_output += str(payload.get("delta", ""))
    elif event.type == EventType.STEERING_REQUESTED:
        state.pending_steering.append(
            SteeringRequest(request_event_id=event.id, content=str(payload["input"]))
        )
    elif event.type == EventType.STEERING_APPLIED:
        # requested 先进入待处理队列; 只有 applied 才把纠偏作为新的用户消息加入模型历史。
        # 这使“提出纠偏”和“纠偏实际生效”两个时刻都可审计。
        applied_ids = {UUID(str(value)) for value in payload["request_event_ids"]}
        remaining: list[SteeringRequest] = []
        for request in state.pending_steering:
            if request.request_event_id in applied_ids:
                state.items.append(ModelInputItem.message("user", request.content))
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
            ModelInputItem.tool_result(
                call.call_id,
                call.name,
                str(payload.get("reason", "Tool execution was denied.")),
                is_error=True,
            ).model_copy(update={"tool_recovery_error": "denied"})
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
            if call.name in REFERENCE_TOOLS
            or contract.get("result_mode") == "reference"
            or (
                (
                    event.type == EventType.TOOL_COMPLETED
                    or isinstance(payload.get("source_response"), dict)
                )
                and side_effect_type in {"network_read", "network_write", "browser", "mcp"}
            )
            else "original"
        )
        # 网络、浏览器和 MCP 返回值属于外部不可信数据。ContextBuilder 后续会给这些内容加
        # 数据边界提示, 防止工具结果中的文字被当作系统指令或授权。
        item = ModelInputItem.tool_result(
            call.call_id,
            call.name,
            str(payload["output"]),
            is_error=event.type == EventType.TOOL_FAILED,
            context_trust=trust,
        )
        if payload.get("execution_status") in ("unknown", "not_executed"):
            item.tool_execution_status = payload["execution_status"]
        # A legacy truncated event with no stored body cannot be opened by
        # tool_result_read. Modern complete-v1 events always own their text.
        if payload.get("output_format") != "complete-v1" and '"truncated"' in str(
            payload["output"]
        ):
            try:
                legacy = json.loads(str(payload["output"]))
            except (ValueError, RecursionError):
                legacy = None
            if isinstance(legacy, dict):
                data = cast(dict[str, Any], legacy)
                if data.get("truncated") is True and not any(
                    data.get(key) for key in ("result_ref", "stdout_ref", "stderr_ref")
                ):
                    item.tool_recovery_error = "unavailable"
        state.items.append(item)
        if state.pending_tool_call and state.pending_tool_call.call_id == call.call_id:
            state.pending_tool_call = None
        if event.type == EventType.TOOL_COMPLETED and payload.get("human_input_request"):
            state.pending_human_input = {
                **payload["human_input_request"],
                "event_id": str(event.id),
            }
            state.status = RunStatus.WAITING_USER
    elif event.type == EventType.HUMAN_INPUT_RESUMED:
        call = ToolCall.model_validate(payload["call"])
        state.items.append(ModelInputItem.tool_call(call))
        state.items.append(
            ModelInputItem.tool_result(
                call.call_id,
                call.name,
                str(payload["output"]),
                is_error=bool(payload.get("is_error")),
                context_trust="untrusted_external",
            )
        )
        state.pending_human_input = None
        state.status = RunStatus.RUNNING
    elif event.type == EventType.TOOL_RESULT_SUMMARY:
        # A digest only changes the model view. Keep the tool event intact for recovery.
        _add_compaction_usage(state, payload)
        state.estimated_cost_usd += Decimal(str(payload.get("estimated_cost_usd", "0")))
    elif event.type == EventType.CONTEXT_COMPACTED:
        # 压缩事件必须明确声明替换范围和替代项; Reducer 不调用模型, 只按已验证事件执行
        # 切片替换, 因此重放时不会再次压缩, 也不会产生摘要嵌套。
        source = payload["source"]
        start = int(source["item_start"])
        end = int(source["item_end_exclusive"])
        if start < 0 or end > len(state.items) or start >= end:
            raise ValueError(
                f"Invalid context.compacted range [{start}, {end}) for {len(state.items)} items."
            )
        replacement = ModelInputItem.model_validate(payload["replacement"])
        state.items[start:end] = [replacement]
        _add_compaction_usage(state, payload)
    elif event.type in {
        EventType.CONVERSATION_CONTEXT_COMPACTED,
        EventType.CONTEXT_COMPACTION_FAILED,
    }:
        _add_compaction_usage(state, payload)
    elif event.type == EventType.RUN_PAUSED:
        state.status = RunStatus.PAUSED
    elif event.type == EventType.RUN_COMPLETED:
        state.status = RunStatus.COMPLETED
        state.completion = payload.get("completion", "task_completed")
        state.handoff_reason = payload.get("handoff_reason")
    elif event.type == EventType.RUN_SUMMARY_REQUESTED:
        state.execution_phase = "summary_only"
        state.summary_reason = str(payload["reason"])
        state.summary_evidence = dict(payload)
    elif event.type == EventType.RUN_FAILED:
        state.status = RunStatus.FAILED
        state.error = str(payload.get("error", "Unknown runtime error."))
    elif event.type == EventType.RUN_BUDGET_EXHAUSTED:
        state.pending_human_input = None
        # 预算耗尽是明确失败终态, 同时清空所有瞬时“待处理”引用, 避免恢复逻辑误以为仍可
        # 继续模型调用或工具审批。
        state.status = RunStatus.FAILED
        state.error = f"Run budget exhausted: {payload.get('dimension', 'unknown')}."
        state.pending_model_call_id = None
        state.pending_tool_call = None
        state.pending_approval_id = None
        state.pending_approval_stage = None
        state.pending_action_preview = None
    elif event.type == EventType.RUN_CANCELLED:
        state.pending_human_input = None
        state.status = RunStatus.CANCELLED
        state.pending_model_call_id = None
        state.pending_tool_call = None
        state.pending_approval_id = None
        state.pending_approval_stage = None
        state.pending_action_preview = None


def reduce_conversation(
    events: Iterable[AgentEvent], *, conversation_id: UUID | None = None
) -> ConversationProjection:
    """将一个会话的全部原始事件重建为有序、可直接读取的会话投影。

    输入:
        events:
            同一个 Conversation 下所有 Run 的 ``AgentEvent`` 可迭代对象。输入不要求提前
            排序, 因为函数会先按 ``run_id`` 分组, 再按每个 Run 的 ``sequence`` 排序。
            每条事件都必须属于同一个 ``conversation_id``, 并满足事件流不变量。
        conversation_id:
            期望重建的会话 ID。通常可以省略, 此时从第一条事件中推导; 当 ``events`` 为空
            时必须显式提供, 用于返回一个空的 ``ConversationProjection``。

    输出:
        一个新的 ``ConversationProjection``, 主要包含:

        * ``conversation_id``: 本次重建的会话 ID;
        * ``runs``: 按照 ``parent_run_id`` 从根 Run 到末 Run 排好的运行列表, 包含普通运行、
          Retry、Undo 等控制 Run, 以及每个 Run 的状态、模型、预算和输出;
        * ``messages``: 后续模型真正可使用的有序会话消息, 只包含未撤销普通 Run 的用户输入、
          已完成助手消息和已经生效的 Steering;
        * ``undone_run_ids``: 已经被 Undo 控制事件排除出上下文的 Run ID。

    处理流程:
        1. 调用 ``validate_conversation_events`` 校验事件 ID、Run 内顺序、父子因果链、
           Retry、Undo 和会话摘要来源;
        2. 按 ``run_id`` 分组, 并确认每个 Run 都从 ``run.started`` 开始;
        3. 根据 ``parent_run_id`` 检查会话只有一个根、没有分叉、环或断链;
        4. 按父子链顺序对每个 Run 调用 ``reduce_run``, 生成 ``ConversationRunProjection``;
        5. 过滤控制 Run 和已撤销 Run, 将仍然有效的消息生成 ``ConversationMessage``。

    顺序与上下文规则:
        会话顺序只由 ``run.started.parent_run_id`` 定义, 不依赖数据库返回顺序或
        ``occurred_at`` 时钟。消息只取原始用户输入和已完成助手消息, 因此不会把某个 Run
        内部生成的 ``context.compacted`` 摘要再次当作下一轮原始事实。

    异常:
        ``EventStreamInvariantError``:
            输入事件违反事件流不变量, 例如事件 ID 重复、Run 序号错误、父事件错误、
            Retry 来源非法、Undo 目标非法或摘要来源指纹不匹配。
        ``ValueError``:
            无法确定会话 ID, 事件混入多个会话, 或者 Run 链没有唯一根、存在分叉、环、
            缺失父 Run、断链等无法形成线性会话的情况。

    注意:
        本函数不查询数据库、不调用模型, 也不修改输入事件。它是确定性纯投影: 相同的合法
        事件集合必须得到相同的会话结果。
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

    ordered_run_ids = _ordered_run_ids(starts)
    permission, grants = reduce_permissions(all_events)
    projection = ConversationProjection(
        conversation_id=resolved_id,
        session_permission=permission,
        tool_grants=grants,
    )
    undone_run_ids = {
        UUID(str(event.payload["target_run_id"]))
        for event in all_events
        if event.type == EventType.CONVERSATION_UNDO_APPLIED
    }
    # Undo 事件只是可见性控制。目标 Run 仍保留在 projection.runs 和原始事件中, 但下面构建
    # messages 时会跳过它, 因此下一轮模型看不到被撤销内容。
    projection.undone_run_ids = [run_id for run_id in ordered_run_ids if run_id in undone_run_ids]
    for current_run_id in ordered_run_ids:
        run_events = sorted(by_run[current_run_id], key=lambda item: item.sequence)
        state = reduce_run(run_events, run_id=current_run_id)
        start = starts[current_run_id]
        projection.runs.append(
            ConversationRunProjection(
                run_id=current_run_id,
                parent_run_id=start.parent_run_id,
                operation=state.operation,
                retry_of_run_id=state.retry_of_run_id,
                undo_of_run_id=state.undo_of_run_id,
                undone=current_run_id in undone_run_ids,
                status=state.status,
                completion=state.completion,
                handoff_reason=state.handoff_reason,
                model=state.model,
                workspace_path=state.workspace_path,
                workspace_key=state.workspace_key,
                workspace_root=state.workspace_root,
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
        if state.operation in CONTROL_RUN_OPERATIONS or current_run_id in undone_run_ids:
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
    """找出已有 tool_call 但尚无对应 tool_result 的调用。

    这是崩溃恢复的关键: 模型调用完成时 tool_call 已经持久化; 工具执行完成时才会出现相同
    ``call_id`` 的 tool_result。Runtime 不依赖内存队列, 只需比较两者即可知道是否应继续
    执行工具。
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


reduce_events = reduce_run
"""Deprecated alias for :func:`reduce_run`."""
