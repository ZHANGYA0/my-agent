"""每次模型调用的容量预算; 容量阈值不包含任意提前清理比例。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ContextBudget:
    context_window_tokens: int
    max_output_tokens: int
    max_input_tokens: int | None = None
    context_window_is_input_only: bool = False
    observed_underestimation_tokens: int | None = None

    @property
    def input_capacity(self) -> int:
        window_input = (
            self.context_window_tokens
            if self.context_window_is_input_only
            else self.context_window_tokens - self.max_output_tokens
        )
        if self.max_input_tokens is not None:
            window_input = min(window_input, self.max_input_tokens)
        return max(0, window_input)

    @property
    def safety_margin(self) -> int:
        observed = (
            self.observed_underestimation_tokens + 256
            if self.observed_underestimation_tokens is not None
            else 0
        )
        return max(2_048, (self.input_capacity + 19) // 20, observed)

    @property
    def input_budget(self) -> int:
        return max(0, self.input_capacity - self.safety_margin)
