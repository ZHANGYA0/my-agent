"""把项目观测端口适配到 OpenTelemetry, 并默认执行字段白名单和内容脱敏。

业务模块只调用 ``Observability.start_span / increment / record``。本文件负责:

* 只允许 ``semantics.py`` 中审核过的 Span 属性和 Metric;
* 截断字符串, 丢弃 Prompt、模型正文、工具参数等未知字段;
* 错误只记录异常类型, 不自动导出异常消息和堆栈;
* Telemetry 后端失败时静默降级, 绝不影响 Runtime 或重复外部副作用。

Telemetry 是事实事件的旁路观察者, 不参与预算、路由、状态和权限判断。
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter

from opentelemetry.metrics import Counter, Histogram, Meter
from opentelemetry.trace import Span, Status, StatusCode, Tracer

from my_agent.observability import semantics as sem
from my_agent.observability.content import ContentEncoder, Direction
from my_agent.observability.protocol import SpanHandle, TelemetryValue
from my_agent.observability.semantics import (
    ACTION_DIGEST,
    API_AUTH_CONFIGURED,
    API_VERSION,
    APPROVAL_COUNT_METRIC,
    APPROVAL_ID,
    APPROVAL_STAGE,
    ARTIFACT_BYTES,
    ARTIFACT_BYTES_METRIC,
    ARTIFACT_COUNT,
    ARTIFACT_COUNT_METRIC,
    ARTIFACT_ID,
    ATTACHMENT_BYTES,
    ATTACHMENT_ID,
    BUDGET_DIMENSION,
    BUDGET_LIMIT,
    BUDGET_OBSERVED,
    CONTEXT_COMPACTION_COUNT_METRIC,
    CONTEXT_DROPPED_ITEMS,
    CONTEXT_NESTING_DEPTH,
    CONTEXT_PRIOR_AVAILABLE,
    CONTEXT_PRIOR_SELECTED,
    CONTEXT_SCOPE,
    CONTEXT_SOURCE_ITEMS,
    CONTEXT_TOKENS_AFTER,
    CONTEXT_TOKENS_BEFORE,
    CONTEXT_TRUST_LEVEL,
    CONVERSATION_ID,
    COST_USAGE_METRIC,
    ERROR_TYPE,
    ESTIMATED_COST_USD,
    EVENT_COUNT_METRIC,
    EVENT_SCHEMA_VERSION,
    HTTP_REQUEST_METHOD,
    HTTP_RESPONSE_STATUS_CODE,
    HTTP_ROUTE,
    INPUT_TOKENS,
    METRIC_EVENT_TYPE,
    METRIC_OPERATION,
    METRIC_RESULT,
    METRIC_SOURCE_KIND,
    METRIC_TOKEN_DIRECTION,
    MODEL_CALL_ID,
    MODEL_CAPABILITY_PROMPT_CACHING,
    MODEL_CAPABILITY_REASONING_EFFORT,
    MODEL_CAPABILITY_STREAMING,
    MODEL_CAPABILITY_TOOL_CALLING,
    MODEL_COUNT_METRIC,
    MODEL_FALLBACK_COUNT,
    MODEL_NAME,
    MODEL_ROUTE_CATALOG_VERSION,
    MODEL_ROUTE_ID,
    MODEL_ROUTE_PROVIDER,
    OPERATION,
    OPERATION_COUNT_METRIC,
    OPERATION_DURATION_METRIC,
    OUTPUT_TOKENS,
    POLICY_BASIS,
    POLICY_OUTCOME,
    PROJECT_ID,
    PROJECTION_EVENT_COUNT,
    PROJECTION_EVENT_TYPE,
    PROVIDER_NAME,
    REASONING_EFFORT,
    RETRY_COUNT_METRIC,
    RETRY_SOURCE_RUN_ID,
    RUN_COUNT_METRIC,
    RUN_ID,
    RUN_STATUS,
    SANDBOX_BACKEND,
    SANDBOX_EXIT_CODE,
    SANDBOX_TIMED_OUT,
    SOURCE_COUNT,
    STEERING_APPLIED_COUNT,
    STEERING_REQUEST_ID,
    STORAGE_EVENT_COUNT,
    STORAGE_OPERATION,
    TOKEN_USAGE_METRIC,
    TOOL_CALL_ID,
    TOOL_CONTRACT_VERSION,
    TOOL_COUNT_METRIC,
    TOOL_MAX_RESULT_BYTES,
    TOOL_NAME,
    TOOL_RECOVERY,
    TOOL_RESULT_BYTES,
    TOOL_RESULT_TRUNCATED,
    TOOL_RISK_LEVEL,
    TOOL_SIDE_EFFECT_TYPE,
    TUI_SESSION_ENDED_COUNT_METRIC,
    TUI_SESSION_STARTED_COUNT_METRIC,
    TUI_TURN_FAILED_COUNT_METRIC,
    TURN_COUNT_METRIC,
    TURN_ID,
    UNDO_TARGET_RUN_ID,
)

# Span 属性允许携带调用关联 ID, 便于沿 Run -> Turn -> Model/Tool 追踪单次请求。正文和 Secret
# 没有进入该集合, 即使业务代码误传也会在 TelemetryPolicy 中被丢弃。
_ALLOWED_ATTRIBUTES = frozenset(
    {
        RUN_ID,
        API_VERSION,
        API_AUTH_CONFIGURED,
        HTTP_REQUEST_METHOD,
        HTTP_RESPONSE_STATUS_CODE,
        CONVERSATION_ID,
        CONTEXT_SOURCE_ITEMS,
        CONTEXT_TOKENS_BEFORE,
        CONTEXT_TOKENS_AFTER,
        CONTEXT_TRUST_LEVEL,
        CONTEXT_NESTING_DEPTH,
        CONTEXT_DROPPED_ITEMS,
        CONTEXT_PRIOR_AVAILABLE,
        CONTEXT_PRIOR_SELECTED,
        CONTEXT_SCOPE,
        TURN_ID,
        MODEL_CALL_ID,
        MODEL_CAPABILITY_STREAMING,
        MODEL_CAPABILITY_TOOL_CALLING,
        MODEL_CAPABILITY_REASONING_EFFORT,
        MODEL_CAPABILITY_PROMPT_CACHING,
        TOOL_CALL_ID,
        TOOL_CONTRACT_VERSION,
        TOOL_MAX_RESULT_BYTES,
        APPROVAL_ID,
        APPROVAL_STAGE,
        ACTION_DIGEST,
        ARTIFACT_ID,
        ARTIFACT_COUNT,
        ARTIFACT_BYTES,
        PROJECT_ID,
        ATTACHMENT_ID,
        ATTACHMENT_BYTES,
        SOURCE_COUNT,
        BUDGET_DIMENSION,
        BUDGET_LIMIT,
        BUDGET_OBSERVED,
        OPERATION,
        RUN_STATUS,
        RETRY_SOURCE_RUN_ID,
        STEERING_REQUEST_ID,
        STEERING_APPLIED_COUNT,
        PROVIDER_NAME,
        MODEL_NAME,
        MODEL_ROUTE_ID,
        MODEL_ROUTE_PROVIDER,
        MODEL_ROUTE_CATALOG_VERSION,
        MODEL_FALLBACK_COUNT,
        INPUT_TOKENS,
        OUTPUT_TOKENS,
        POLICY_OUTCOME,
        POLICY_BASIS,
        PROJECTION_EVENT_TYPE,
        PROJECTION_EVENT_COUNT,
        ESTIMATED_COST_USD,
        REASONING_EFFORT,
        TOOL_NAME,
        TOOL_RECOVERY,
        TOOL_RESULT_BYTES,
        TOOL_RESULT_TRUNCATED,
        TOOL_RISK_LEVEL,
        TOOL_SIDE_EFFECT_TYPE,
        ERROR_TYPE,
        EVENT_SCHEMA_VERSION,
        UNDO_TARGET_RUN_ID,
        HTTP_ROUTE,
        SANDBOX_BACKEND,
        SANDBOX_EXIT_CODE,
        SANDBOX_TIMED_OUT,
        STORAGE_OPERATION,
        STORAGE_EVENT_COUNT,
    }
)

# Metric 名称必须预注册, 避免动态名称持续创建新 instrument。
_ALLOWED_METRICS = frozenset(
    {
        OPERATION_COUNT_METRIC,
        OPERATION_DURATION_METRIC,
        EVENT_COUNT_METRIC,
        RUN_COUNT_METRIC,
        TURN_COUNT_METRIC,
        MODEL_COUNT_METRIC,
        TOOL_COUNT_METRIC,
        APPROVAL_COUNT_METRIC,
        RETRY_COUNT_METRIC,
        CONTEXT_COMPACTION_COUNT_METRIC,
        ARTIFACT_COUNT_METRIC,
        ARTIFACT_BYTES_METRIC,
        TOKEN_USAGE_METRIC,
        COST_USAGE_METRIC,
        TUI_SESSION_STARTED_COUNT_METRIC,
        TUI_SESSION_ENDED_COUNT_METRIC,
        TUI_TURN_FAILED_COUNT_METRIC,
    }
)

# Metric 标签要求比 Span 更严格: 不能包含 run_id 等高基数标识, 只保留可聚合维度。
_ALLOWED_METRIC_ATTRIBUTES = frozenset(
    {
        METRIC_OPERATION,
        METRIC_RESULT,
        METRIC_EVENT_TYPE,
        METRIC_TOKEN_DIRECTION,
        METRIC_SOURCE_KIND,
        RUN_STATUS,
        PROVIDER_NAME,
        TOOL_NAME,
        TOOL_RISK_LEVEL,
        BUDGET_DIMENSION,
        SANDBOX_BACKEND,
        STORAGE_OPERATION,
        HTTP_REQUEST_METHOD,
        HTTP_ROUTE,
        ERROR_TYPE,
    }
)


@dataclass(frozen=True, slots=True)
class TelemetryPolicy:
    """Span 的默认最小采集策略, 未知字段一律丢弃。

    这是防止正文泄漏的最后一道通用边界。调用处仍应主动只传必要语义字段, 不能把白名单
    当作随意传入敏感对象的理由。
    """

    allowed_attributes: frozenset[str] = _ALLOWED_ATTRIBUTES
    max_string_length: int = 256

    def filter_attributes(
        self, attributes: Mapping[str, TelemetryValue] | None
    ) -> dict[str, TelemetryValue]:
        """过滤未批准字段, 并截断过长字符串以限制导出体积。"""

        if not attributes:
            return {}
        filtered: dict[str, TelemetryValue] = {}
        for name, value in attributes.items():
            if name not in self.allowed_attributes:
                continue
            filtered[name] = value[: self.max_string_length] if isinstance(value, str) else value
        return filtered


@dataclass(frozen=True, slots=True)
class MetricPolicy:
    """Metrics 只允许预注册名称和低基数标签, 防止基数爆炸。"""

    allowed_metrics: frozenset[str] = _ALLOWED_METRICS
    allowed_attributes: frozenset[str] = _ALLOWED_METRIC_ATTRIBUTES
    max_string_length: int = 64

    def filter_attributes(
        self, attributes: Mapping[str, TelemetryValue] | None
    ) -> dict[str, TelemetryValue]:
        if not attributes:
            return {}
        return {
            name: value[: self.max_string_length] if isinstance(value, str) else value
            for name, value in attributes.items()
            if name in self.allowed_attributes
        }


class _OpenTelemetrySpanHandle:
    """包装 SDK Span, 为核心代码提供受策略约束的最小操作面。"""

    def __init__(self, span: Span, policy: TelemetryPolicy, content: ContentEncoder | None) -> None:
        self._span = span
        self._policy = policy
        self._content = content
        self.failed = False

    def set_io(self, direction: Direction, value: object) -> None:
        if self._content is None or not self._span.is_recording():
            return
        try:
            self._span.set_attributes(self._content.encode(direction, value))
        except Exception:
            # Serialization errors must not interrupt a tool or replay a model call.
            self._span.set_attribute(f"my_agent.{direction}_capture_failed", True)

    def set_attribute(self, name: str, value: TelemetryValue) -> None:
        filtered = self._policy.filter_attributes({name: value})
        if name in filtered:
            self._span.set_attribute(name, filtered[name])

    def set_error(self, error_type: str) -> None:
        # 异常消息和 stacktrace 可能包含 Prompt、工具参数或 Secret, 0B 默认只记录类型。
        self.set_attribute(ERROR_TYPE, error_type)
        self._span.set_status(Status(StatusCode.ERROR))
        self.failed = True


class OpenTelemetryObservability:
    """把项目观测端口投影到调用方提供的 Tracer 和可选 Meter。

    ``start_span`` 还会自动记录统一的操作次数与耗时; ``increment`` 和 ``record`` 中的所有
    SDK 异常都被吞掉, 因为观测失败不能改变 Agent 的业务结果。
    """

    def __init__(
        self,
        tracer: Tracer,
        policy: TelemetryPolicy | None = None,
        *,
        meter: Meter | None = None,
        metric_policy: MetricPolicy | None = None,
        content: ContentEncoder | None = None,
    ) -> None:
        self._tracer = tracer
        self._policy = policy or TelemetryPolicy()
        self._meter = meter
        self._metric_policy = metric_policy or MetricPolicy()
        self._content = content
        self._counters: dict[str, Counter] = {}
        self._histograms: dict[str, Histogram] = {}

    @contextmanager
    def start_span(
        self,
        name: str,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> Generator[SpanHandle, None, None]:
        """建立 Span, 上下文退出时统一记录状态、次数和耗时。"""

        safe_attributes = self._policy.filter_attributes(attributes)
        started = perf_counter()
        with self._tracer.start_as_current_span(
            name,
            attributes=safe_attributes,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            content = self._content if name in (sem.MODEL_SPAN, sem.TOOL_SPAN) else None
            handle = _OpenTelemetrySpanHandle(span, self._policy, content)
            try:
                yield handle
            except Exception as error:
                # 禁止 SDK 默认 record_exception, 以免异常消息或堆栈夹带 Prompt、工具参数和
                # Secret; 这里只记录经过策略允许的异常类型。
                handle.set_error(type(error).__name__)
                raise
            finally:
                metric_attributes = {
                    METRIC_OPERATION: name,
                    METRIC_RESULT: "error" if handle.failed else "ok",
                }
                self.increment(OPERATION_COUNT_METRIC, attributes=metric_attributes)
                self.record(
                    OPERATION_DURATION_METRIC,
                    perf_counter() - started,
                    metric_attributes,
                )

    def increment(
        self,
        name: str,
        value: int = 1,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> None:
        """增加白名单 Counter; 未配置 Meter 或发生导出错误时直接降级为空操作。"""

        if self._meter is None or name not in self._metric_policy.allowed_metrics:
            return
        try:
            instrument = self._counters.get(name)
            if instrument is None:
                instrument = self._meter.create_counter(name, unit=_counter_unit(name))
                self._counters[name] = instrument
            instrument.add(value, self._metric_policy.filter_attributes(attributes))
        except Exception:
            # Telemetry failure must not affect Runtime or repeat a side effect.
            return

    def record(
        self,
        name: str,
        value: int | float,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> None:
        """记录白名单 Histogram; 观测后端失败不会向业务调用方传播。"""

        if self._meter is None or name not in self._metric_policy.allowed_metrics:
            return
        try:
            instrument = self._histograms.get(name)
            if instrument is None:
                instrument = self._meter.create_histogram(name, unit=_metric_unit(name))
                self._histograms[name] = instrument
            instrument.record(value, self._metric_policy.filter_attributes(attributes))
        except Exception:
            return


def _metric_unit(name: str) -> str:
    if name == OPERATION_DURATION_METRIC:
        return "s"
    if name == COST_USAGE_METRIC:
        return "USD"
    if name == TOKEN_USAGE_METRIC:
        return "{token}"
    if name == ARTIFACT_BYTES_METRIC:
        return "By"
    return "1"


def _counter_unit(name: str) -> str:
    if name == TOKEN_USAGE_METRIC:
        return "{token}"
    return "{event}"
