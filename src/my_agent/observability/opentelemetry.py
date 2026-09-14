"""OpenTelemetry tracing adapter, 默认执行字段白名单和内容脱敏."""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from opentelemetry.trace import Span, Status, StatusCode, Tracer

from my_agent.observability.protocol import SpanHandle, TelemetryValue
from my_agent.observability.semantics import (
    ACTION_DIGEST,
    API_AUTH_CONFIGURED,
    API_VERSION,
    APPROVAL_ID,
    APPROVAL_STAGE,
    ARTIFACT_BYTES,
    ARTIFACT_COUNT,
    ARTIFACT_ID,
    BUDGET_DIMENSION,
    BUDGET_LIMIT,
    BUDGET_OBSERVED,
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
    ERROR_TYPE,
    ESTIMATED_COST_USD,
    EVENT_SCHEMA_VERSION,
    HTTP_REQUEST_METHOD,
    HTTP_RESPONSE_STATUS_CODE,
    INPUT_TOKENS,
    MODEL_CALL_ID,
    MODEL_CAPABILITY_PROMPT_CACHING,
    MODEL_CAPABILITY_REASONING_EFFORT,
    MODEL_CAPABILITY_STREAMING,
    MODEL_CAPABILITY_TOOL_CALLING,
    MODEL_FALLBACK_COUNT,
    MODEL_NAME,
    MODEL_ROUTE_CATALOG_VERSION,
    MODEL_ROUTE_ID,
    MODEL_ROUTE_PROVIDER,
    OPERATION,
    OUTPUT_TOKENS,
    POLICY_BASIS,
    POLICY_OUTCOME,
    PROJECTION_EVENT_COUNT,
    PROJECTION_EVENT_TYPE,
    PROVIDER_NAME,
    REASONING_EFFORT,
    RETRY_SOURCE_RUN_ID,
    RUN_ID,
    RUN_STATUS,
    STEERING_APPLIED_COUNT,
    STEERING_REQUEST_ID,
    TOOL_CALL_ID,
    TOOL_CONTRACT_VERSION,
    TOOL_MAX_RESULT_BYTES,
    TOOL_NAME,
    TOOL_RECOVERY,
    TOOL_RESULT_BYTES,
    TOOL_RESULT_TRUNCATED,
    TOOL_RISK_LEVEL,
    TOOL_SIDE_EFFECT_TYPE,
    TURN_ID,
    UNDO_TARGET_RUN_ID,
)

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
    }
)


@dataclass(frozen=True, slots=True)
class TelemetryPolicy:
    """默认最小采集策略; 未知字段一律丢弃."""

    allowed_attributes: frozenset[str] = _ALLOWED_ATTRIBUTES
    max_string_length: int = 256

    def filter_attributes(
        self, attributes: Mapping[str, TelemetryValue] | None
    ) -> dict[str, TelemetryValue]:
        if not attributes:
            return {}
        filtered: dict[str, TelemetryValue] = {}
        for name, value in attributes.items():
            if name not in self.allowed_attributes:
                continue
            filtered[name] = value[: self.max_string_length] if isinstance(value, str) else value
        return filtered


class _OpenTelemetrySpanHandle:
    def __init__(self, span: Span, policy: TelemetryPolicy) -> None:
        self._span = span
        self._policy = policy

    def set_attribute(self, name: str, value: TelemetryValue) -> None:
        filtered = self._policy.filter_attributes({name: value})
        if name in filtered:
            self._span.set_attribute(name, filtered[name])

    def set_error(self, error_type: str) -> None:
        # 异常消息和 stacktrace 可能包含 Prompt、工具参数或 Secret, 0B 默认只记录类型。
        self.set_attribute(ERROR_TYPE, error_type)
        self._span.set_status(Status(StatusCode.ERROR))


class OpenTelemetryObservability:
    """把项目观测端口投影到调用方提供的 OpenTelemetry Tracer."""

    def __init__(self, tracer: Tracer, policy: TelemetryPolicy | None = None) -> None:
        self._tracer = tracer
        self._policy = policy or TelemetryPolicy()

    @contextmanager
    def start_span(
        self,
        name: str,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> Generator[SpanHandle, None, None]:
        safe_attributes = self._policy.filter_attributes(attributes)
        with self._tracer.start_as_current_span(
            name,
            attributes=safe_attributes,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            handle = _OpenTelemetrySpanHandle(span, self._policy)
            try:
                yield handle
            except Exception as error:
                handle.set_error(type(error).__name__)
                raise
