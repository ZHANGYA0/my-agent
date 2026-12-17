"""核心 Runtime 使用的最小观测端口.

这里不暴露 OpenTelemetry 类型。观测数据是 AgentEvent 的可丢弃投影, 不能反向控制
Runtime 状态。
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import Literal, Protocol

type TelemetryValue = str | bool | int | float


class SpanHandle(Protocol):
    """Runtime 在一个观测区间内允许执行的有限操作."""

    def set_attribute(self, name: str, value: TelemetryValue) -> None: ...

    def set_error(self, error_type: str) -> None: ...

    def set_io(self, direction: Literal["input", "output"], value: object) -> None: ...


class Observability(Protocol):
    """可由 OpenTelemetry 或测试实现替换的 Span/Metrics 创建端口."""

    def start_span(
        self,
        name: str,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> AbstractContextManager[SpanHandle]: ...

    def increment(
        self,
        name: str,
        value: int = 1,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> None: ...

    def record(
        self,
        name: str,
        value: int | float,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> None: ...


class _NoopSpan:
    def set_io(self, direction: Literal["input", "output"], value: object) -> None:
        pass

    def set_attribute(self, name: str, value: TelemetryValue) -> None:
        del name, value

    def set_error(self, error_type: str) -> None:
        del error_type


class NoopObservability:
    """默认实现; 未配置 SDK 时不产生数据, 也不影响 Agent 行为."""

    @contextmanager
    def start_span(
        self,
        name: str,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> Generator[SpanHandle, None, None]:
        del name, attributes
        yield _NoopSpan()

    def increment(
        self,
        name: str,
        value: int = 1,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> None:
        del name, value, attributes

    def record(
        self,
        name: str,
        value: int | float,
        attributes: Mapping[str, TelemetryValue] | None = None,
    ) -> None:
        del name, value, attributes
