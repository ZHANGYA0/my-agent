"""Numeric stream diagnostics; never retain model text, URLs or credentials."""

from __future__ import annotations

import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

FrameKind = Literal["reasoning", "text", "tool", "other"]


@dataclass(slots=True)
class StreamAttemptActivity:
    attempt: int
    timeout_seconds: float
    started: float = field(default_factory=time.monotonic)
    first_frame: float | None = None
    last_frame: float | None = None
    last_progress: float | None = None
    first_delivered: float | None = None
    max_frame_gap: float = 0.0
    frame_counts: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    delivered_counts: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    on_progress: Callable[[], None] | None = field(default=None, repr=False)

    def frame(self, kind: FrameKind) -> None:
        now = time.monotonic()
        self.max_frame_gap = max(self.max_frame_gap, now - (self.last_frame or self.started))
        self.first_frame = self.first_frame if self.first_frame is not None else now
        self.last_frame = now
        self.frame_counts[kind] = self.frame_counts.get(kind, 0) + 1
        if kind != "other":
            self.progress()

    def progress(self) -> None:
        self.last_progress = time.monotonic()
        if self.on_progress is not None:
            self.on_progress()

    def delivered(self, kind: str, *, meaningful: bool = False) -> None:
        if self.first_delivered is None:
            self.first_delivered = time.monotonic()
        self.delivered_counts[kind] = self.delivered_counts.get(kind, 0) + 1
        if meaningful:
            self.progress()

    def snapshot(self, outcome: str) -> dict[str, Any]:
        now = time.monotonic()
        return {
            "attempt": self.attempt,
            "outcome": outcome,
            "timeout_seconds": self.timeout_seconds,
            "timeout_mode": "stream_idle",
            "elapsed_seconds": round(now - self.started, 6),
            "first_adapter_frame_seconds": (
                round(self.first_frame - self.started, 6) if self.first_frame is not None else None
            ),
            "first_delivered_event_seconds": (
                round(self.first_delivered - self.started, 6)
                if self.first_delivered is not None
                else None
            ),
            "last_adapter_frame_seconds": (
                round(self.last_frame - self.started, 6) if self.last_frame is not None else None
            ),
            "silent_seconds_at_end": round(now - (self.last_frame or self.started), 6),
            "meaningful_silent_seconds_at_end": round(
                now - (self.last_progress or self.started), 6
            ),
            "max_adapter_frame_gap_seconds": round(self.max_frame_gap, 6),
            "adapter_frame_counts": dict(self.frame_counts),
            "delivered_event_counts": dict(self.delivered_counts),
        }


# Set/reset only within one awaited read. Async-generator consumers may resume
# consecutive reads in different tasks; a token must never span an outward yield.
current_stream_activity: ContextVar[StreamAttemptActivity | None] = ContextVar(
    "current_stream_activity", default=None
)


def record_adapter_frame(kind: FrameKind) -> None:
    if activity := current_stream_activity.get():
        activity.frame(kind)


def record_response_frame(event_type: object, delta: object) -> None:
    """Responses protocol metadata/empty deltas must not extend idle time."""

    kind: FrameKind = "other"
    if isinstance(delta, str) and delta:
        if event_type in {"response.reasoning_text.delta", "response.reasoning_summary_text.delta"}:
            kind = "reasoning"
        elif event_type == "response.output_text.delta":
            kind = "text"
        elif event_type == "response.function_call_arguments.delta":
            kind = "tool"
    record_adapter_frame(kind)
