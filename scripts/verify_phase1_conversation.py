"""运行最小化的真实 Provider 连续对话验收检查。

建议先把本脚本当作端到端源码的“总目录”, 按下面的顺序阅读:

1. ``main`` 创建临时工作区和配置, 并调用 ``build_container`` 装配完整依赖。
2. ``AgentService.start`` 发起首轮运行, Runtime 把输入、模型和预算写成 ``run.started``。
3. 关闭并重建容器后调用 ``follow_up``, 证明会话依赖数据库事件而不是进程内存。
4. ``retry`` 创建新的子 Run; ``undo`` 再创建控制 Run, 二者都不修改旧事件。
5. ``runtime.start`` 与 ``steer`` 并发, 验证纠偏只在下一次模型调用前的安全点生效。
6. 使用不受模型支持的 ``reasoning_effort``, 验证请求会在发送给 Provider 前被拦截。
7. 通过真实 WebSocket 重走启动、路由、流式响应和预算快照链路。
8. 最后检查事件因果链、敏感级别、调用关联、上下文压缩及各种终态。

核心调用链:
``脚本 -> composition.bootstrap -> application.service -> runtime.loop
-> context / models -> storage -> reducer``。

详细事件和检查结果写入 ``logs/phase1-conversation-debug.log``; 终端只显示日志路径和
最终是否通过, 避免大量事件导致终端历史被截断。
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from fastapi.testclient import TestClient

from my_agent.apps.api import create_app
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.domain.models import (
    ModelPricing,
    ModelProviderCapabilities,
    ModelRoute,
    RunBudget,
    RunStatus,
)
from my_agent.models.providers.deepseek import DEEPSEEK_DEFAULT_MODEL

# 固定响应可减少模型输出差异, 使验收结果可以精确比较。
_CODE = "ORCHID-741"
_INSTRUCTIONS = (
    "这是一个确定性的对话连续性检查。当被要求记住代码时, 请仅回复 ACK。"
    "当被要求回忆代码时, 请仅回复该代码, 不要添加标点符号。"
)
_STEERING_RESULT = "STEERING-APPLIED"
_STEERING_INSTRUCTIONS = (
    "遵循用户最新一条消息。对于初始请求, 请仅回复 DRAFT。"
    f"如果用户更正请求, 请仅回复 {_STEERING_RESULT}。"
)
_WEBSOCKET_RESULT = "WEBSOCKET-OK"
_DEBUG_LOG_PATH = Path(__file__).resolve().parents[1] / "logs" / "phase1-conversation-debug.log"


def _initialize_debug_log() -> None:
    """创建日志目录, 并清空上一次运行留下的调试日志。"""

    _DEBUG_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _DEBUG_LOG_PATH.write_text("", encoding="utf-8")


def _append_debug_log(content: str) -> None:
    """将调试内容追加到 UTF-8 日志文件。"""

    with _DEBUG_LOG_PATH.open("a", encoding="utf-8") as log_file:
        log_file.write(content)


def _compact_debug_value(value: Any) -> Any:
    """递归压缩调试值, 保留结构但避免长文本和大型列表刷屏。"""

    if isinstance(value, str):
        return value if len(value) <= 200 else f"{value[:197]}..."
    if isinstance(value, dict):
        mapping = cast(dict[object, object], value)
        return {str(key): _compact_debug_value(item) for key, item in mapping.items()}
    if isinstance(value, (list, tuple)):
        sequence = cast(list[object] | tuple[object, ...], value)
        items = [_compact_debug_value(item) for item in sequence[:20]]
        if len(sequence) > 20:
            items.append(f"... 另有 {len(sequence) - 20} 项")
        return items
    return value


def _print_debug(title: str, data: Any) -> None:
    """按易读格式将一个调试阶段写入日志。"""

    content = json.dumps(
        _compact_debug_value(data),
        ensure_ascii=False,
        indent=2,
        default=str,
    )
    _append_debug_log(f"\n{'=' * 16} {title} {'=' * 16}\n{content}\n")


def _event_debug_view(event: AgentEvent) -> dict[str, Any]:
    """提取事件时间线中最有助于排查流程的字段。"""

    return {
        "sequence": event.sequence,
        "type": event.type.value,
        "run_id": str(event.run_id),
        "conversation_id": (
            str(event.conversation_id) if event.conversation_id is not None else None
        ),
        "parent_event_id": (
            str(event.parent_event_id) if event.parent_event_id is not None else None
        ),
        "model_call_id": (str(event.model_call_id) if event.model_call_id is not None else None),
        "sensitivity": event.sensitivity.value,
        "payload": event.payload,
    }


def _print_run_debug(title: str, state: Any, events: list[AgentEvent]) -> None:
    """打印一轮运行的状态摘要和完整事件时间线。"""

    status = getattr(state, "status", None)
    _print_debug(
        title,
        {
            "状态摘要": {
                "status": getattr(status, "value", status),
                "run_id": getattr(state, "run_id", None),
                "conversation_id": getattr(state, "conversation_id", None),
                "parent_run_id": getattr(state, "parent_run_id", None),
                "retry_of_run_id": getattr(state, "retry_of_run_id", None),
                "output": getattr(state, "output", None),
            },
            "事件数量": len(events),
            "事件时间线": [_event_debug_view(event) for event in events],
        },
    )


def verify_real_websocket(root: Path) -> tuple[bool, dict[str, Any]]:
    """验证真实模型通过 WebSocket 调用时的传输、预算和路由行为。"""

    # 使用独立数据库, 避免 WebSocket 场景与其他验收场景互相污染。
    settings = Settings(
        provider="deepseek",
        database_url=f"sqlite+aiosqlite:///{(root / 'websocket.db').as_posix()}",
        workspace=root,
        instructions=f"请仅回复 {_WEBSOCKET_RESULT}, 不要包含其他内容。",
        model_routes=[
            ModelRoute(
                route_id="deepseek-primary",
                catalog_version="phase1-catalog-v1",
                provider="deepseek",
                model=DEEPSEEK_DEFAULT_MODEL,
                capabilities=ModelProviderCapabilities(streaming=True, tool_calling=True),
                pricing=ModelPricing(
                    version="phase1-verification-v1",
                    input_usd_per_million_tokens=Decimal(1),
                    output_usd_per_million_tokens=Decimal(1),
                ),
                max_task_difficulty="complex",
            )
        ],
    )
    application = create_app(settings)
    frames: list[dict[str, Any]] = []
    with TestClient(application) as client:
        # 能力接口的结果稍后会与运行事件中的能力快照交叉校验。
        capability_view = client.get("/v1/capabilities").json()
        with client.websocket_connect("/v1/ws") as ws:
            ws.send_json(
                {
                    "request_id": "real-websocket",
                    "action": "start",
                    "input": "请返回要求的验证响应。",
                    "budget": {
                        "max_turns": 2,
                        "max_total_tokens": 10000,
                        "max_output_tokens_per_call": 128,
                        "max_wall_time_seconds": 60,
                        "max_cost_usd": "0.1",
                        "pricing": {
                            "version": "phase1-verification-v1",
                            "input_usd_per_million_tokens": "1",
                            "output_usd_per_million_tokens": "1",
                        },
                    },
                }
            )
            while True:
                frame: dict[str, Any] = ws.receive_json()
                frames.append(frame)
                # operation.completed 和 error 都表示本次传输已经到达终态。
                if frame["type"] in {"operation.completed", "error"}:
                    break

    # 从传输帧中提取关键生命周期事件, 便于逐项生成诊断结果。
    events = [frame["event"] for frame in frames if frame["type"] == "event"]
    completed = next((event for event in events if event["type"] == "run.completed"), None)
    model_started = next((event for event in events if event["type"] == "model.started"), None)
    model_completed = next((event for event in events if event["type"] == "model.completed"), None)
    route_selected = next(
        (event for event in events if event["type"] == "model.route_selected"), None
    )
    model_failed = next((event for event in events if event["type"] == "model.failed"), None)
    failure_text = str(model_failed["payload"].get("error", "")) if model_failed else ""

    # checks 保留诊断字段; 只有 acceptance_keys 中的字段参与最终判定。
    checks = {
        "event_types": [event["type"] for event in events],
        "model_failure_category": (
            model_failed["payload"].get("category") if model_failed is not None else None
        ),
        "model_failure_types": (
            str(model_failed["payload"].get("error", "")).split(":", maxsplit=2)[:2]
            if model_failed is not None
            else []
        ),
        "model_failure_signals": {
            signal: signal.lower() in failure_text.lower()
            for signal in (
                "different loop",
                "event loop is closed",
                "aclose",
                "generator",
                "cancel scope",
                "timeout",
            )
        },
        "has_events": bool(events),
        "transport_completed": frames[-1]["type"] == "operation.completed",
        "has_delta": any(event["type"] == "message.delta" for event in events),
        "run_completed": completed is not None,
        "output_cap_forwarded": model_started is not None
        and model_started["payload"].get("max_output_tokens") == 128,
        "usage_within_total": model_completed is not None
        and int(model_completed["payload"]["usage"].get("total_tokens", 0)) <= 10000,
        "budget_snapshotted": all(
            events[0]["payload"].get("budget", {}).get(key) == value
            for key, value in {
                "max_turns": 2,
                "max_total_tokens": 10000,
                "max_output_tokens_per_call": 128,
                "max_wall_time_seconds": 60.0,
                "max_cost_usd": "0.1",
            }.items()
        )
        and bool(events[0]["payload"].get("budget", {}).get("deadline_at")),
        "versioned_cost_recorded": model_completed is not None
        and Decimal(model_completed["payload"].get("estimated_cost_usd", "0")) > 0
        and events[0]["payload"]["budget"]["pricing"]["version"] == "phase1-verification-v1",
        "route_selected": route_selected is not None
        and model_started is not None
        and route_selected["payload"].get("route_id") == "deepseek-primary"
        and route_selected["payload"].get("catalog_version") == "phase1-catalog-v1"
        and route_selected.get("model_call_id") == model_started.get("model_call_id"),
        "expected_output": completed is not None
        and str(completed["payload"].get("output", "")).strip() == _WEBSOCKET_RESULT,
        "capability_view": capability_view["provider"] == "router"
        and capability_view["default_model"] == "auto"
        and capability_view["capabilities"]
        == {
            "streaming": True,
            "tool_calling": True,
            "reasoning_effort": False,
            "prompt_caching": False,
        }
        and events[0]["payload"].get("model_capabilities") == capability_view["capabilities"],
    }
    acceptance_keys = {
        "has_events",
        "transport_completed",
        "has_delta",
        "run_completed",
        "output_cap_forwarded",
        "usage_within_total",
        "budget_snapshotted",
        "versioned_cost_recorded",
        "route_selected",
        "expected_output",
        "capability_view",
    }
    verified = all(bool(checks[key]) for key in acceptance_keys)
    _print_debug(
        "7. WebSocket 真实调用",
        {
            "是否通过": verified,
            "能力视图": capability_view,
            "接收帧数量": len(frames),
            "事件时间线": events,
            "检查结果": checks,
        },
    )
    return verified, checks


async def verify_real_segmented_context(root: Path) -> tuple[bool, dict[str, Any]]:
    """验证旧消息压缩成摘要后, 模型仍能从分段上下文中准确回忆信息。"""

    # 将原始消息窗口压缩到两条, 确保本场景一定触发上下文分段与压缩。
    settings = Settings(
        provider="deepseek",
        database_url=f"sqlite+aiosqlite:///{(root / 'segmented-context.db').as_posix()}",
        workspace=root,
        instructions=_INSTRUCTIONS,
        conversation_history_max_messages=2,
        conversation_summary_segment_messages=2,
        conversation_summary_max_segments=2,
    )
    container = await build_container(settings)
    conversation_id = uuid4()
    first_run_id = conversation_id
    second_run_id = uuid4()
    try:
        # 直接写入两轮历史事件, 构造“验证码已离开原始消息窗口”的前置状态。
        await container.event_store.append(
            first_run_id,
            EventType.RUN_STARTED,
            {
                "input": f"请记住验证码 {_CODE}。",
                "model": settings.resolved_model,
                "instructions": settings.instructions,
            },
            expected_sequence=0,
            conversation_id=conversation_id,
        )
        await container.event_store.append(
            first_run_id,
            EventType.MESSAGE_COMPLETED,
            {"role": "assistant", "content": "ACK"},
            expected_sequence=1,
            conversation_id=conversation_id,
        )
        await container.event_store.append(
            first_run_id,
            EventType.RUN_COMPLETED,
            {"output": "ACK"},
            expected_sequence=2,
            conversation_id=conversation_id,
        )
        await container.event_store.append(
            second_run_id,
            EventType.RUN_STARTED,
            {
                "input": "这是用于填充近期上下文窗口的无关内容。",
                "model": settings.resolved_model,
                "instructions": settings.instructions,
            },
            expected_sequence=0,
            conversation_id=conversation_id,
            parent_run_id=first_run_id,
        )
        await container.event_store.append(
            second_run_id,
            EventType.MESSAGE_COMPLETED,
            {"role": "assistant", "content": "FILLER"},
            expected_sequence=1,
            conversation_id=conversation_id,
        )
        await container.event_store.append(
            second_run_id,
            EventType.RUN_COMPLETED,
            {"output": "FILLER"},
            expected_sequence=2,
            conversation_id=conversation_id,
        )

        # 发起第三轮真实调用, 验证摘要能够把第一轮验证码带入模型上下文。
        result = await container.service.follow_up(
            conversation_id,
            "我让你记住的验证码是什么?",
            model=settings.resolved_model,
            instructions=settings.instructions,
        )
        compacted = next(
            (
                event
                for event in result.events
                if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
            ),
            None,
        )
        window = next(
            (event for event in result.events if event.type == EventType.CONTEXT_WINDOW_SELECTED),
            None,
        )
        source = compacted.payload.get("source") if compacted is not None else None
        source_payload = cast(dict[str, Any], source) if isinstance(source, dict) else None

        # 同时验证召回结果和压缩事件结构, 防止只凭模型偶然答对而误判通过。
        checks = {
            "event_types": [event.type.value for event in result.events],
            "run_completed": result.state.status == RunStatus.COMPLETED,
            "exact_recall": result.state.output is not None
            and result.state.output.strip() == _CODE,
            "compaction_recorded": compacted is not None,
            "untrusted": compacted is not None
            and compacted.payload.get("trust_level") == "structure_validated_untrusted",
            "non_nested": compacted is not None and compacted.payload.get("nesting_depth") == 1,
            "raw_source_only": source_payload is not None
            and source_payload.get("contains_summary") is False,
            "window_recorded": window is not None,
            "one_summary_selected": window is not None
            and window.payload.get("summary_segments_selected") == 1,
            "two_raw_selected": window is not None
            and window.payload.get("raw_messages_selected") == 2,
        }
        verified = all(bool(value) for key, value in checks.items() if key != "event_types")
        _print_run_debug("1. 分段上下文压缩与召回", result.state, result.events)
        _print_debug("1.1 分段上下文检查结果", {"是否通过": verified, **checks})
        return verified, checks
    finally:
        await container.close()


async def main() -> int:
    """运行全部连续对话验收场景, 将详细过程写入日志并输出简要结果。"""

    _initialize_debug_log()
    print(f"详细调试日志: {_DEBUG_LOG_PATH}")
    with tempfile.TemporaryDirectory(prefix="my-agent-phase1-") as temporary:
        root = Path(temporary)
        database_url = f"sqlite+aiosqlite:///{(root / 'conversation.db').as_posix()}"
        settings = Settings(
            provider="deepseek",
            database_url=database_url,
            workspace=root,
            instructions=_INSTRUCTIONS,
        )
        (
            context_compaction_verified,
            context_compaction_checks,
        ) = await verify_real_segmented_context(root)

        # 第一轮写入验证码; 关闭容器后再恢复对话, 以覆盖跨容器持久化路径。
        first_container = await build_container(settings)
        try:
            first = await first_container.service.start(
                f"请记住验证码 {_CODE}。",
                model=settings.resolved_model,
                instructions=settings.instructions,
            )
            conversation_id = first.state.conversation_id
            if conversation_id is None:
                raise RuntimeError("新运行未提供 conversation_id。")
            _print_run_debug("2. 第一轮: 记住验证码", first.state, first.events)
        finally:
            await first_container.close()

        # 第二个容器依次覆盖追问、重试、撤销、运行中转向和能力保护场景。
        second_container = await build_container(settings)
        try:
            second = await second_container.service.follow_up(
                conversation_id,
                "我让你记住的验证码是什么?",
                model=settings.resolved_model,
                instructions=settings.instructions,
            )
            _print_run_debug("3. 第二轮: 跨容器召回验证码", second.state, second.events)

            second_before_retry = await second_container.event_store.load(second.state.run_id)
            retried = await second_container.service.retry(second.state.run_id)
            _print_run_debug("4. 重试第二轮", retried.state, retried.events)

            undo_view = await second_container.service.undo(conversation_id)
            second_after_undo = await second_container.event_store.load(second.state.run_id)
            conversation = undo_view
            _print_debug(
                "5. 撤销重试后的对话视图",
                {
                    "运行数量": len(conversation.conversation.runs),
                    "消息数量": len(conversation.conversation.messages),
                    "已撤销运行": conversation.conversation.undone_run_ids,
                    "撤销事件": [
                        _event_debug_view(event)
                        for event in conversation.events
                        if event.type == EventType.CONVERSATION_UNDO_APPLIED
                    ],
                    "原第二轮事件是否保持不变": second_before_retry == second_after_undo,
                },
            )

            # 等首个增量产生后提交转向请求, 验证请求只在安全点应用。
            steering_events: list[AgentEvent] = []
            steering_stream = second_container.runtime.start(
                "现在请给出初始响应。",
                model=settings.resolved_model,
                instructions=_STEERING_INSTRUCTIONS,
            )
            while True:
                event = await anext(steering_stream)
                steering_events.append(event)
                if event.type == EventType.MESSAGE_DELTA:
                    break
            steering_request = await second_container.runtime.steer(
                steering_events[0].run_id,
                f"更正: 请仅回复 {_STEERING_RESULT}。",
            )
            steering_events.extend([event async for event in steering_stream])
            steering = await second_container.service.get(steering_events[0].run_id)
            _print_run_debug("6. 运行中转向", steering.state, steering.events)

            # 当前模型不支持 reasoning_effort, 调用应在接触 Provider 前被预算守卫拒绝。
            reasoning_guard = await second_container.service.start(
                "此内容不得发送给 Provider。",
                model=settings.resolved_model,
                instructions=settings.instructions,
                budget=RunBudget(
                    reasoning_effort="high",
                    max_output_tokens_per_call=32,
                    max_cost_usd=Decimal("0.1"),
                    pricing=ModelPricing(
                        version="phase1-verification-v1",
                        input_usd_per_million_tokens=Decimal(1),
                        output_usd_per_million_tokens=Decimal(1),
                    ),
                ),
            )
            _print_run_debug(
                "6.1 不支持推理能力时的调用守卫",
                reasoning_guard.state,
                reasoning_guard.events,
            )
        finally:
            await second_container.close()

        websocket_verified, websocket_checks = verify_real_websocket(root)

        # 每轮内部事件必须首尾相连, 后续轮次也必须指向上一轮的末事件。
        causal_chain = (
            first.events[0].parent_event_id is None
            and all(
                current.parent_event_id == previous.id
                for previous, current in pairwise(first.events)
            )
            and second.events[0].parent_event_id == first.events[-1].id
            and all(
                current.parent_event_id == previous.id
                for previous, current in pairwise(second.events)
            )
            and retried.events[0].parent_event_id == second.events[-1].id
            and all(
                current.parent_event_id == previous.id
                for previous, current in pairwise(retried.events)
            )
        )

        # 含用户输入或模型输出的事件都必须按敏感数据记录。
        content_types = {
            EventType.RUN_STARTED,
            EventType.MODEL_COMPLETED,
            EventType.MESSAGE_COMPLETED,
            EventType.RUN_COMPLETED,
        }
        content_is_sensitive = all(
            event.sensitivity == SensitivityLevel.SENSITIVE
            for event in [*first.events, *second.events]
            if event.type in content_types
        )

        # 每次模型调用的开始与结果事件必须共享同一个 model_call_id。
        model_started_ids = [
            event.model_call_id
            for event in [*first.events, *second.events]
            if event.type == EventType.MODEL_STARTED
        ]
        model_result_ids = [
            event.model_call_id
            for event in [*first.events, *second.events]
            if event.type in {EventType.MODEL_COMPLETED, EventType.MODEL_FAILED}
        ]
        model_calls_correlated = (
            bool(model_started_ids)
            and all(model_call_id is not None for model_call_id in model_started_ids)
            and model_started_ids == model_result_ids
        )

        # 增量文本拼接结果必须与最终输出完全一致。
        streamed_text = all(
            any(event.type == EventType.MESSAGE_DELTA for event in run.events)
            and "".join(
                str(event.payload["delta"])
                for event in run.events
                if event.type == EventType.MESSAGE_DELTA
            )
            == (run.state.output or "")
            for run in (first, second)
        )

        # 转向应发生在第一轮模型调用结束后、第二轮模型调用开始前。
        steering_applied_event = next(
            (event for event in steering.events if event.type == EventType.STEERING_APPLIED),
            None,
        )
        steering_model_starts = [
            event for event in steering.events if event.type == EventType.MODEL_STARTED
        ]
        steering_model_results = [
            event
            for event in steering.events
            if event.type in {EventType.MODEL_COMPLETED, EventType.MODEL_FAILED}
        ]
        steering_safe_point = (
            steering_applied_event is not None
            and len(steering_model_starts) == 2
            and [event.model_call_id for event in steering_model_starts]
            == [event.model_call_id for event in steering_model_results]
            and any(
                event.type == EventType.MESSAGE_COMPLETED
                and event.sequence < steering_applied_event.sequence
                for event in steering.events
            )
            and steering_applied_event.sequence < steering_model_starts[1].sequence
        )
        steering_applied = (
            steering.state.status == RunStatus.COMPLETED
            and steering.state.output is not None
            and steering.state.output.strip() == _STEERING_RESULT
            and sum(event.type == EventType.STEERING_REQUESTED for event in steering.events) == 1
            and any(
                event.type == EventType.STEERING_APPLIED
                and event.payload.get("request_event_ids") == [str(steering_request.id)]
                and event.sensitivity == SensitivityLevel.INTERNAL
                for event in steering.events
            )
            and steering_request.sensitivity == SensitivityLevel.SENSITIVE
            and steering_safe_point
            and "".join(
                str(event.payload["delta"])
                for event in steering.events
                if event.type == EventType.MESSAGE_DELTA
            ).endswith(_STEERING_RESULT)
        )

        # 重试会创建新运行和新模型调用, 但保留到原运行的追溯关系。
        retry_model_call_ids = [
            event.model_call_id for event in retried.events if event.type == EventType.MODEL_STARTED
        ]
        source_model_call_ids = [
            event.model_call_id for event in second.events if event.type == EventType.MODEL_STARTED
        ]
        retry_verified = (
            retried.state.status == RunStatus.COMPLETED
            and retried.state.output is not None
            and retried.state.output.strip() == _CODE
            and retried.state.retry_of_run_id == second.state.run_id
            and retried.state.parent_run_id == second.state.run_id
            and any(
                event.type == EventType.RUN_RETRY_STARTED
                and event.payload.get("source_run_id") == str(second.state.run_id)
                for event in retried.events
            )
            and bool(retry_model_call_ids)
            and set(retry_model_call_ids).isdisjoint(source_model_call_ids)
        )

        # 撤销只修改对话视图, 不得篡改已持久化的原始运行事件。
        undo_verified = (
            conversation.conversation.undone_run_ids == [retried.state.run_id]
            and len(conversation.conversation.runs) == 4
            and second_before_retry == second_after_undo
            and all(
                message.run_id != retried.state.run_id
                for message in conversation.conversation.messages
            )
            and any(
                event.type == EventType.CONVERSATION_UNDO_APPLIED
                and event.payload.get("target_run_id") == str(retried.state.run_id)
                for event in conversation.events
            )
        )

        # 所有运行都应保存实际使用的模型能力, 确保后续审计可复现。
        capabilities_snapshotted = all(
            run.state.model_capabilities is not None
            and run.state.model_capabilities.streaming
            and run.state.model_capabilities.tool_calling
            and not run.state.model_capabilities.reasoning_effort
            and not run.state.model_capabilities.prompt_caching
            for run in (first, second, retried, steering)
        )

        # 能力不匹配必须在 MODEL_STARTED 之前终止, 保证提示词未发送给 Provider。
        reasoning_guarded = (
            reasoning_guard.events[-1].type == EventType.RUN_BUDGET_EXHAUSTED
            and reasoning_guard.events[-1].payload.get("dimension") == "reasoning_capability"
            and all(event.type != EventType.MODEL_STARTED for event in reasoning_guard.events)
        )

        # 所有子场景同时通过才视为 Phase 1 连续对话验收通过。
        passed = (
            first.state.status == RunStatus.COMPLETED
            and second.state.status == RunStatus.COMPLETED
            and second.state.output is not None
            and second.state.output.strip() == _CODE
            and second.state.run_id != first.state.run_id
            and second.state.parent_run_id == first.state.run_id
            and len(conversation.conversation.runs) == 4
            and causal_chain
            and content_is_sensitive
            and model_calls_correlated
            and streamed_text
            and steering_applied
            and retry_verified
            and undo_verified
            and websocket_verified
            and capabilities_snapshotted
            and reasoning_guarded
            and context_compaction_verified
        )

        _print_debug(
            "8. 关键断言汇总",
            {
                "因果链完整": causal_chain,
                "敏感内容已标记": content_is_sensitive,
                "模型调用已关联": model_calls_correlated,
                "流式文本与最终输出一致": streamed_text,
                "转向已在安全点应用": steering_applied,
                "重试验证通过": retry_verified,
                "撤销验证通过": undo_verified,
                "WebSocket 验证通过": websocket_verified,
                "模型能力已快照": capabilities_snapshotted,
                "不支持的能力已提前拦截": reasoning_guarded,
                "上下文压缩验证通过": context_compaction_verified,
            },
        )

        # 完整汇总写入日志; 终端只显示最终结果和日志位置。
        report = {
            "provider": "deepseek",
            "first_status": first.state.status.value,
            "second_status": second.state.status.value,
            "same_conversation": second.state.conversation_id == conversation_id,
            "distinct_runs": second.state.run_id != first.state.run_id,
            "parent_linked": second.state.parent_run_id == first.state.run_id,
            "causal_chain_complete": causal_chain,
            "content_is_sensitive": content_is_sensitive,
            "model_calls_correlated": model_calls_correlated,
            "streamed_text": streamed_text,
            "steering_applied": steering_applied,
            "steering_safe_point": steering_safe_point,
            "retry_verified": retry_verified,
            "undo_verified": undo_verified,
            "websocket_verified": websocket_verified,
            "websocket_checks": websocket_checks,
            "capabilities_snapshotted": capabilities_snapshotted,
            "reasoning_guarded_before_provider": reasoning_guarded,
            "context_compaction_verified": context_compaction_verified,
            "context_compaction_checks": context_compaction_checks,
            "context_recall": second.state.output is not None
            and second.state.output.strip() == _CODE,
            "conversation_runs": len(conversation.conversation.runs),
            "passed": passed,
        }
        _print_debug("9. 最终验收报告", report)
        print(f"验收结果: {'通过' if passed else '未通过'}")
        print(f"完整过程: {_DEBUG_LOG_PATH}")
        return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
