"""从 append-only AgentEvent 派生低基数 Metrics。

这是“事件 -> 可丢弃派生数据”的另一条路径: SQL 查询投影用于检索, Metrics 用于聚合趋势。
两者都不能成为 Runtime 的事实依据, 也不能因写入失败让 EventStore 重复 append。
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, cast

from my_agent.domain.events import AgentEvent, EventType
from my_agent.observability.protocol import Observability
from my_agent.observability.semantics import (
    APPROVAL_COUNT_METRIC,
    ARTIFACT_BYTES_METRIC,
    ARTIFACT_COUNT_METRIC,
    CONTEXT_COMPACTION_COUNT_METRIC,
    COST_USAGE_METRIC,
    EVENT_COUNT_METRIC,
    METRIC_EVENT_TYPE,
    METRIC_RESULT,
    METRIC_SOURCE_KIND,
    METRIC_TOKEN_DIRECTION,
    MODEL_COUNT_METRIC,
    PROVIDER_NAME,
    RETRY_COUNT_METRIC,
    RUN_COUNT_METRIC,
    RUN_STATUS,
    TOKEN_USAGE_METRIC,
    TOOL_COUNT_METRIC,
    TOOL_NAME,
    TURN_COUNT_METRIC,
)


class EventMetricProjector:
    """把关键生命周期事件转换成计数器、Token、费用和大小指标。

    只使用事件类型、结果、Provider、工具名等受控低基数标签; run_id、conversation_id、
    Prompt、输出和异常消息不能成为 Metric 标签。``record`` 捕获所有异常, 确保指标 SDK
    故障不会回滚事实或触发业务重试。
    """

    def __init__(self, observability: Observability) -> None:
        self._observability = observability

    def record(self, event: AgentEvent) -> None:
        """尽力投影一条已提交事件; 任何异常都降级为丢失该条指标。"""

        try:
            self._record(event)
        except Exception:
            return

    def _record(self, event: AgentEvent) -> None:
        """按事件类型映射指标; 每条事件首先统一增加 EVENT_COUNT_METRIC。"""

        event_type = event.type
        self._observability.increment(
            EVENT_COUNT_METRIC,
            attributes={METRIC_EVENT_TYPE: event_type.value},
        )
        if event_type == EventType.RUN_STARTED:
            self._observability.increment(
                RUN_COUNT_METRIC,
                attributes={RUN_STATUS: "started"},
            )
        elif event_type in {
            EventType.RUN_COMPLETED,
            EventType.RUN_FAILED,
            EventType.RUN_CANCELLED,
        }:
            self._observability.increment(
                RUN_COUNT_METRIC,
                attributes={RUN_STATUS: event_type.value.removeprefix("run.")},
            )
        elif event_type == EventType.TURN_STARTED:
            self._observability.increment(TURN_COUNT_METRIC)
        elif event_type in {
            EventType.MODEL_STARTED,
            EventType.MODEL_COMPLETED,
            EventType.MODEL_FAILED,
        }:
            result = {
                EventType.MODEL_STARTED: "started",
                EventType.MODEL_COMPLETED: "ok",
                EventType.MODEL_FAILED: "error",
            }[event_type]
            attributes: dict[str, str] = {METRIC_RESULT: result}
            provider = event.payload.get("provider")
            if isinstance(provider, str):
                attributes[PROVIDER_NAME] = provider
            self._observability.increment(MODEL_COUNT_METRIC, attributes=attributes)
            if event_type == EventType.MODEL_COMPLETED:
                self._record_usage(event.payload)
        elif event_type in {
            EventType.TOOL_STARTED,
            EventType.TOOL_COMPLETED,
            EventType.TOOL_FAILED,
        }:
            result = {
                EventType.TOOL_STARTED: "started",
                EventType.TOOL_COMPLETED: "ok",
                EventType.TOOL_FAILED: "error",
            }[event_type]
            attributes = {METRIC_RESULT: result}
            tool_name = _tool_name(event.payload)
            if tool_name is not None:
                attributes[TOOL_NAME] = tool_name
            self._observability.increment(TOOL_COUNT_METRIC, attributes=attributes)
        elif event_type == EventType.TOOL_APPROVAL_REQUIRED:
            self._observability.increment(APPROVAL_COUNT_METRIC)
        elif event_type == EventType.RUN_RETRY_STARTED:
            self._observability.increment(RETRY_COUNT_METRIC)
        elif event_type in {
            EventType.CONTEXT_COMPACTED,
            EventType.CONVERSATION_CONTEXT_COMPACTED,
            EventType.CONTEXT_COMPACTION_FAILED,
        }:
            self._observability.increment(
                CONTEXT_COMPACTION_COUNT_METRIC,
                attributes={
                    METRIC_RESULT: (
                        "error" if event_type == EventType.CONTEXT_COMPACTION_FAILED else "ok"
                    )
                },
            )
        elif event_type == EventType.TOOL_RESULT_SUMMARY:
            self._record_usage(event.payload)
        elif event_type == EventType.ARTIFACT_CREATED:
            source_kind = event.payload.get("source_kind")
            artifact_attributes = (
                {METRIC_SOURCE_KIND: source_kind} if isinstance(source_kind, str) else None
            )
            self._observability.increment(ARTIFACT_COUNT_METRIC, attributes=artifact_attributes)
            total_bytes = event.payload.get("total_bytes")
            if isinstance(total_bytes, int) and total_bytes >= 0:
                self._observability.record(
                    ARTIFACT_BYTES_METRIC,
                    total_bytes,
                    artifact_attributes,
                )

    def _record_usage(self, payload: dict[str, Any]) -> None:
        usage = payload.get("usage")
        if isinstance(usage, dict):
            typed_usage = cast(dict[str, Any], usage)
            for direction, field in (("input", "input_tokens"), ("output", "output_tokens")):
                value = typed_usage.get(field)
                if isinstance(value, int) and value >= 0:
                    self._observability.increment(
                        TOKEN_USAGE_METRIC,
                        value,
                        {METRIC_TOKEN_DIRECTION: direction},
                    )
        try:
            cost = Decimal(str(payload.get("estimated_cost_usd", "0")))
        except InvalidOperation:
            return
        if cost >= 0:
            self._observability.record(COST_USAGE_METRIC, float(cost))


def _tool_name(payload: dict[str, Any]) -> str | None:
    call = payload.get("call")
    if isinstance(call, dict):
        name = cast(dict[str, Any], call).get("name")
        if isinstance(name, str):
            return name
    name = payload.get("tool_name") or payload.get("name")
    return name if isinstance(name, str) else None
