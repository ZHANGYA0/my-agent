"""带超时、退避、错误分类和客户端限流的模型门面."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, cast

from my_agent.domain.models import (
    ModelCapabilities,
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


@dataclass(frozen=True, slots=True)
class ModelGatewayOptions:
    max_attempts: int = 3
    timeout_seconds: float = 60.0
    initial_backoff_seconds: float = 0.5
    max_backoff_seconds: float = 8.0
    requests_per_minute: int = 0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1.")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        if self.requests_per_minute < 0:
            raise ValueError("requests_per_minute cannot be negative.")


class _SlidingWindowRateLimiter:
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
    """把任意 Provider 包装成一致的可靠调用语义."""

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
    def capabilities(self) -> ModelCapabilities:
        """透传显式声明; 旧 adapter 只保守推断可检测的 streaming。"""

        if isinstance(self._provider, CapabilityAwareModelProvider):
            return self._provider.capabilities
        return ModelCapabilities(streaming=isinstance(self._provider, StreamingModelProvider))

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """仅重试可恢复错误, 并在最终失败时给出稳定分类."""

        last_error: ModelProviderError | None = None
        for attempt in range(1, self._options.max_attempts + 1):
            await self._limiter.acquire()
            try:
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
        """只在首个流事件前重试; 已交付 delta 后失败不得重放前缀."""

        if not isinstance(self._provider, StreamingModelProvider):
            response = await self.generate(request)
            if response.final_text:
                yield ModelStreamEvent.text_delta(response.final_text)
            yield ModelStreamEvent.completed(response)
            return

        for attempt in range(1, self._options.max_attempts + 1):
            await self._limiter.acquire()
            emitted = False
            try:
                async with asyncio.timeout(self._options.timeout_seconds):
                    provider_stream = self._provider.stream(request)
                    async with aclosing(
                        cast(AsyncGenerator[ModelStreamEvent, None], provider_stream)
                    ) as stream:
                        async for event in stream:
                            emitted = True
                            yield event
                return
            except Exception as error:
                classified = classify_provider_error(error, attempts=attempt)
                if emitted or not classified.retryable or attempt == self._options.max_attempts:
                    raise classified from error
                delay = min(
                    self._options.initial_backoff_seconds * (2 ** (attempt - 1)),
                    self._options.max_backoff_seconds,
                )
                await self._sleep(delay)


def classify_provider_error(error: Exception, *, attempts: int) -> ModelProviderError:
    """按 HTTP 状态和常见 SDK 异常名分类, 不导入厂商异常类型."""

    if isinstance(error, ModelProviderError):
        return error
    name = type(error).__name__
    status_code = _status_code(error)
    if isinstance(error, TimeoutError) or "Timeout" in name:
        kind, retryable = ProviderErrorKind.TIMEOUT, True
    elif status_code == 429 or "RateLimit" in name:
        kind, retryable = ProviderErrorKind.RATE_LIMIT, True
    elif status_code in {408, 409, 425} or (status_code is not None and status_code >= 500):
        kind, retryable = ProviderErrorKind.TRANSIENT, True
    elif "Connection" in name:
        kind, retryable = ProviderErrorKind.TRANSIENT, True
    elif status_code in {401, 403} or "Authentication" in name or "Permission" in name:
        kind, retryable = ProviderErrorKind.AUTHENTICATION, False
    elif status_code in {400, 404, 405, 413, 422}:
        kind, retryable = ProviderErrorKind.INVALID_REQUEST, False
    else:
        kind, retryable = ProviderErrorKind.FATAL, False
    return ModelProviderError(f"{name}: {error}", kind=kind, retryable=retryable, attempts=attempts)


def _status_code(error: Exception) -> int | None:
    value: Any = getattr(error, "status_code", None)
    if isinstance(value, int):
        return value
    response = getattr(error, "response", None)
    response_status: Any = getattr(response, "status_code", None)
    return response_status if isinstance(response_status, int) else None
