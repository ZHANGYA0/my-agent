"""给单个厂商 Provider 增加统一可靠性语义的模型门面。

调用链通常是 ``AgentLoop -> RoutedModelProvider(可选)-> ModelGateway -> 厂商 adapter``。
厂商 adapter 只转换请求/响应; 本类统一处理限流、单次超时、指数退避和异常分类, 使 Runtime
不需要了解 OpenAI、DeepSeek、Anthropic 等 SDK 的具体异常类型。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, cast

from my_agent.context.media import ContextMediaLimits
from my_agent.domain.models import (
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelStreamEvent,
)
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.models.protocol import (
    CapabilityAwareModelProvider,
    ModelProvider,
    StreamingModelProvider,
)
from my_agent.models.stream_activity import StreamAttemptActivity, current_stream_activity
from my_agent.observability.api_capture import api_capture_scope


@dataclass(frozen=True, slots=True)
class ModelGatewayOptions:
    max_attempts: int = 3
    # Streaming: time without meaningful progress, not total generation time.
    # Non-streaming: unchanged per-attempt total timeout.
    timeout_seconds: float = 60.0
    initial_backoff_seconds: float = 0.5
    max_backoff_seconds: float = 8.0
    requests_per_minute: int = 0
    # Opt in: commit only a completed model turn, so a broken stream can be
    # retried without publishing duplicate text or incomplete tool arguments.
    transactional_stream: bool = False
    max_stream_buffer_bytes: int = 8 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1.")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        if self.requests_per_minute < 0:
            raise ValueError("requests_per_minute cannot be negative.")
        if self.max_stream_buffer_bytes < 1:
            raise ValueError("max_stream_buffer_bytes must be positive.")


class _SlidingWindowRateLimiter:
    """进程内滑动窗口限流器, 控制最近 60 秒允许开始的请求数。"""

    def __init__(
        self,
        requests_per_minute: int,
        *,
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._limit = requests_per_minute
        self._sleep = sleep
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """等待直到窗口出现名额; 限制为 0 时表示不启用客户端限流。"""

        if self._limit == 0:
            return
        async with self._lock:
            while True:
                now = time.monotonic()
                while self._timestamps and now - self._timestamps[0] >= 60:
                    self._timestamps.popleft()
                if len(self._timestamps) < self._limit:
                    self._timestamps.append(now)
                    return
                await self._sleep(max(0.0, 60 - (now - self._timestamps[0])))


class ModelGateway:
    """把任意 Provider 包装成一致、可预测的可靠调用语义。

    非流式调用可在可恢复错误后重试; 流式调用只有在尚未向上游交付任何事件时才可重试。
    这一区别很重要: 若已经输出部分文本再从头重试, 用户会收到重复前缀, 事件流也无法通过
    拼接还原最终答案。
    """

    def __init__(
        self,
        provider: ModelProvider,
        options: ModelGatewayOptions | None = None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._provider = provider
        self._options = options or ModelGatewayOptions()
        self._sleep = sleep
        self._limiter = _SlidingWindowRateLimiter(self._options.requests_per_minute, sleep=sleep)

    @property
    def name(self) -> str:
        return self._provider.name

    @property
    def provider_name(self) -> str:
        return self.name

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        """透传显式声明; 旧 adapter 只保守推断可检测的 streaming。"""

        if isinstance(self._provider, CapabilityAwareModelProvider):
            return self._provider.capabilities
        return ModelProviderCapabilities(
            streaming=isinstance(self._provider, StreamingModelProvider)
        )

    def context_media_limits(self, request: ModelRequest) -> ContextMediaLimits:
        limits_for = getattr(self._provider, "context_media_limits", None)
        if callable(limits_for):
            return cast(Callable[[ModelRequest], ContextMediaLimits], limits_for)(request)
        return ContextMediaLimits()

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """执行非流式请求, 仅重试可恢复错误, 并在最终失败时给出稳定分类。

        每次尝试都先经过限流器, 再使用 ``asyncio.wait_for`` 施加网关超时。退避时间按尝试
        次数指数增长但不超过上限; 认证和参数错误不会重试。
        """

        last_error: ModelProviderError | None = None
        for attempt in range(1, self._options.max_attempts + 1):
            await self._limiter.acquire()
            try:
                with api_capture_scope(gateway_attempt=attempt):
                    return await asyncio.wait_for(
                        self._provider.generate(request),
                        timeout=self._options.timeout_seconds,
                    )
            except Exception as error:
                classified = classify_provider_error(error, attempts=attempt)
                last_error = classified
                if not classified.retryable or attempt == self._options.max_attempts:
                    raise classified from error
                delay = min(
                    self._options.initial_backoff_seconds * (2 ** (attempt - 1)),
                    self._options.max_backoff_seconds,
                )
                await self._sleep(delay)
        if last_error is None:  # pragma: no cover
            raise RuntimeError("Model gateway executed no attempts.")
        raise last_error

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        """执行流式请求, 只在首个流事件前重试。

        不支持流式协议的旧 Provider 会降级为一次 ``generate``, 再合成一个文本增量和一个
        completed 事件, 使 AgentLoop 始终只需处理统一流接口。
        """

        if not isinstance(self._provider, StreamingModelProvider):
            response = await self.generate(request)
            for event in ModelStreamEvent.synthesized_from(response):
                yield event
            return

        if self._options.transactional_stream:
            async for event in self._transactional_stream(request):
                yield event
            return

        diagnostics: list[dict[str, Any]] = []
        for attempt in range(1, self._options.max_attempts + 1):
            await self._limiter.acquire()
            emitted = False
            activity = StreamAttemptActivity(attempt, self._options.timeout_seconds)
            try:
                provider_stream = self._provider.stream(request)
                async with aclosing(
                    cast(AsyncGenerator[ModelStreamEvent, None], provider_stream)
                ) as stream:
                    while True:
                        try:
                            event = await self._next_stream_event(stream, activity, attempt)
                        except StopAsyncIteration:
                            break
                        activity.delivered(
                            event.type,
                            meaningful=bool(event.delta)
                            and event.type in {"text_delta", "reasoning_delta"},
                        )
                        if event.response is not None:
                            event = event.model_copy(
                                update={
                                    "response": event.response.model_copy(
                                        update={
                                            "provider_metadata": {
                                                **event.response.provider_metadata,
                                                "gateway_attempts": [
                                                    *diagnostics,
                                                    activity.snapshot("completed"),
                                                ],
                                            }
                                        }
                                    )
                                }
                            )
                        # From this point a retry would duplicate delivered events.
                        emitted = True
                        yield event
                        if event.type == "completed":
                            return
                return
            except Exception as error:
                classified = classify_provider_error(error, attempts=attempt)
                diagnostics.append(activity.snapshot(classified.kind.value))
                classified.attempt_diagnostics = list(diagnostics)
                if emitted or not classified.retryable or attempt == self._options.max_attempts:
                    raise classified from error
                delay = min(
                    self._options.initial_backoff_seconds * (2 ** (attempt - 1)),
                    self._options.max_backoff_seconds,
                )
                await self._sleep(delay)

    async def _transactional_stream(
        self,
        request: ModelRequest,
    ) -> AsyncIterator[ModelStreamEvent]:
        """Retry discarded attempts, never concatenate partial responses.

        The caller still owns the original overall deadline. Adapter progress
        refreshes the existing meaningful-idle watchdog while output is buffered.
        Raw HTTP captures remain independent and include every failed attempt.
        """

        diagnostics: list[dict[str, Any]] = []
        for attempt in range(1, self._options.max_attempts + 1):
            await self._limiter.acquire()
            activity = StreamAttemptActivity(attempt, self._options.timeout_seconds)
            buffered: list[ModelStreamEvent] = []
            buffered_bytes = 0
            counts: dict[str, int] = {}
            try:
                provider_stream = cast(StreamingModelProvider, self._provider).stream(request)
                async with aclosing(
                    cast(AsyncGenerator[ModelStreamEvent, None], provider_stream)
                ) as stream:
                    while True:
                        try:
                            event = await self._next_stream_event(stream, activity, attempt)
                        except StopAsyncIteration as error:
                            raise ModelProviderError(
                                "Model stream ended before a completed response",
                                kind=ProviderErrorKind.TRANSIENT,
                                retryable=True,
                                attempts=attempt,
                            ) from error
                        if event.type in {"text_delta", "reasoning_delta"} and event.delta:
                            activity.progress()
                        counts[event.type] = counts.get(event.type, 0) + 1
                        buffered_bytes += len(event.model_dump_json().encode("utf-8"))
                        if buffered_bytes > self._options.max_stream_buffer_bytes:
                            raise ModelProviderError(
                                "Transactional model stream exceeded its buffer limit",
                                kind=ProviderErrorKind.INVALID_REQUEST,
                                retryable=False,
                                attempts=attempt,
                            )
                        buffered.append(event)
                        if event.type == "completed":
                            if event.response is None:
                                raise ValueError("Completed model stream omitted response")
                            snapshot = activity.snapshot("completed")
                            snapshot.update(
                                buffered_event_counts=dict(counts), buffered_bytes=buffered_bytes
                            )
                            buffered[-1] = event.model_copy(
                                update={
                                    "response": event.response.model_copy(
                                        update={
                                            "provider_metadata": {
                                                **event.response.provider_metadata,
                                                "gateway_attempts": [*diagnostics, snapshot],
                                                "stream_recovery": {
                                                    "mode": "transactional",
                                                    "discarded_attempts": len(diagnostics),
                                                    "incomplete_attempt_usage_unknown": bool(
                                                        diagnostics
                                                    ),
                                                },
                                            },
                                        }
                                    ),
                                }
                            )
                            break
                # Close/exit the provider before committing even one buffered event.
            except Exception as error:
                classified = classify_provider_error(error, attempts=attempt)
                snapshot = activity.snapshot(classified.kind.value)
                snapshot.update(
                    buffered_event_counts=dict(counts),
                    buffered_bytes=buffered_bytes,
                    discarded=True,
                )
                diagnostics.append(snapshot)
                buffered.clear()
                classified.attempts = attempt
                classified.attempt_diagnostics = list(diagnostics)
                if not classified.retryable or attempt == self._options.max_attempts:
                    # Runtime must not multiply this already-owned recovery budget.
                    classified.stream_recovery_exhausted = True
                    raise classified from error
                delay = min(
                    self._options.initial_backoff_seconds * (2 ** (attempt - 1)),
                    self._options.max_backoff_seconds,
                )
                await self._sleep(delay)
                continue
            for event in buffered:
                yield event
            return

    async def _next_stream_event(
        self,
        stream: AsyncIterator[ModelStreamEvent],
        activity: StreamAttemptActivity,
        attempt: int,
    ) -> ModelStreamEvent:
        """One read owns its timeout; adapter-only argument deltas extend it too.

        Never span an outward yield: consumers may resume in a different task.
        A consumer's own processing time is not provider idle time. Raw protocol
        heartbeats/empty deltas do not reschedule this watchdog. The enclosing
        Runtime/benchmark retains ownership of the overall task deadline.
        """

        loop = asyncio.get_running_loop()
        guard = asyncio.timeout(self._options.timeout_seconds)

        def refresh() -> None:
            guard.reschedule(loop.time() + self._options.timeout_seconds)

        token = current_stream_activity.set(activity)
        try:
            async with guard:
                activity.on_progress = refresh
                with api_capture_scope(gateway_attempt=attempt):
                    while True:
                        deadline = guard.when()
                        if deadline is not None and loop.time() >= deadline:
                            raise TimeoutError("Model stream idle timeout exceeded")
                        event = await anext(stream)
                        if event.type in {"text_delta", "reasoning_delta"} and not event.delta:
                            continue
                        return event
        except TimeoutError as error:
            if guard.expired():
                raise TimeoutError("Model stream idle timeout exceeded") from error
            raise
        finally:
            activity.on_progress = None
            current_stream_activity.reset(token)


def classify_provider_error(error: Exception, *, attempts: int) -> ModelProviderError:
    """按 HTTP 状态和常见 SDK 异常名分类, 不导入厂商异常类型。

    分类结果会进入 ``model.failed`` 事件, 供路由降级、诊断和重试策略使用。这里采用保守
    默认值: 无法识别的异常视为不可重试 fatal, 避免未知错误触发重复请求或副作用。
    """

    if isinstance(error, ModelProviderError):
        return error
    name = type(error).__name__
    status_code = _status_code(error)
    if isinstance(error, TimeoutError) or "Timeout" in name:
        kind, retryable = ProviderErrorKind.TIMEOUT, True
    elif status_code == 402:
        # Payment/account capacity is not a temporary request-rate limit.
        # Surface the account-wide blocker so batch callers stop new work.
        kind, retryable = ProviderErrorKind.ACCOUNT_QUOTA, False
    elif status_code == 429 or "RateLimit" in name:
        kind, retryable = ProviderErrorKind.RATE_LIMIT, True
    elif status_code in {408, 409, 425} or (status_code is not None and status_code >= 500):
        kind, retryable = ProviderErrorKind.TRANSIENT, True
    elif name in {"ReadError", "WriteError", "RemoteProtocolError", "ConnectError"} or (
        "Connection" in name
    ):
        kind, retryable = ProviderErrorKind.TRANSIENT, True
    elif status_code in {401, 403} or "Authentication" in name or "Permission" in name:
        kind, retryable = ProviderErrorKind.AUTHENTICATION, False
    elif _is_context_window_error(error, status_code):
        kind, retryable = ProviderErrorKind.CONTEXT_WINDOW, False
    elif status_code in {400, 404, 405, 413, 422}:
        kind, retryable = ProviderErrorKind.INVALID_REQUEST, False
    else:
        kind, retryable = ProviderErrorKind.FATAL, False
    return ModelProviderError(f"{name}: {error}", kind=kind, retryable=retryable, attempts=attempts)


def _is_context_window_error(error: Exception, status_code: int | None) -> bool:
    if status_code not in {400, 413, 422}:
        return False
    code: Any = getattr(error, "code", None)
    body: Any = getattr(error, "body", None)
    if isinstance(body, dict):
        typed_body = cast(dict[str, Any], body)
        nested: Any = typed_body.get("error", typed_body)
        if isinstance(nested, dict):
            code = cast(dict[str, Any], nested).get("code", code)
    if isinstance(code, str) and code.casefold() in {
        "context_length_exceeded",
        "context_window_exceeded",
        "input_tokens_exceeded",
        "prompt_too_long",
    }:
        return True
    message = str(error).casefold()
    return any(
        phrase in message
        for phrase in (
            "maximum context length",
            "context window exceeded",
            "prompt is too long",
            "input is too long",
            "too many input tokens",
        )
    )


def _status_code(error: Exception) -> int | None:
    value: Any = getattr(error, "status_code", None)
    if isinstance(value, int):
        return value
    response = getattr(error, "response", None)
    response_status: Any = getattr(response, "status_code", None)
    return response_status if isinstance(response_status, int) else None
