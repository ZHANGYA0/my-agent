"""Provider 错误的领域化分类."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ProviderErrorKind(StrEnum):
    CONTEXT_WINDOW = "context_window"
    RATE_LIMIT = "rate_limit"
    ACCOUNT_QUOTA = "account_quota"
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
        attempt_diagnostics: list[dict[str, Any]] | None = None,
        stream_recovery_exhausted: bool = False,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.attempts = attempts
        self.attempt_diagnostics = attempt_diagnostics or []
        self.stream_recovery_exhausted = stream_recovery_exhausted


class ModelResponseIncompleteError(RuntimeError):
    """A provider returned a terminal response that is explicitly incomplete."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Model response incomplete: {reason}")
        self.reason = reason
