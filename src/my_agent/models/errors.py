"""Provider 错误的领域化分类."""

from __future__ import annotations

from enum import StrEnum


class ProviderErrorKind(StrEnum):
    CONTEXT_WINDOW = "context_window"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    TRANSIENT = "transient"
    AUTHENTICATION = "authentication"
    INVALID_REQUEST = "invalid_request"
    FATAL = "fatal"


class ModelProviderError(RuntimeError):
    """不泄漏厂商 SDK 类型的最终模型调用错误."""

    def __init__(
        self,
        message: str,
        *,
        kind: ProviderErrorKind,
        retryable: bool,
        attempts: int,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.attempts = attempts


class ModelResponseIncompleteError(RuntimeError):
    """A provider returned a terminal response that is explicitly incomplete."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Model response incomplete: {reason}")
        self.reason = reason
