"""Browser parameter mistakes must be actionable before any approval or I/O."""

from typing import Any

import pytest

from my_agent.domain.models import ToolCall
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.executor import DefaultToolExecutor, ToolArgumentsError
from my_agent.tools.external_protocol import BrowserInteractionResult, BrowserInteractionStep
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class NeverCalledBrowser:
    async def interact(
        self,
        url: str,
        steps: list[BrowserInteractionStep],
        *,
        timeout_seconds: float,
        max_bytes: int,
        context: ToolExecutionContext,
    ) -> BrowserInteractionResult:
        raise AssertionError("validation must not start a browser")


def executor() -> DefaultToolExecutor:
    registry = ToolRegistry()
    registry.register(BrowserInteractTool(NeverCalledBrowser()))
    return DefaultToolExecutor(registry)


def call(step: dict[str, Any]) -> ToolCall:
    return ToolCall(
        call_id="neutral-step",
        name="browser_interact",
        arguments={
            "url": "https://example.org/demo",
            "steps": [step],
        },
    )


@pytest.mark.parametrize(
    "step",
    [
        {"action": "wait", "time_seconds": 3},
        {"action": "click", "selector": "#details", "destination": "unused.png"},
        {"action": "seek", "time_seconds": 12},
        {"action": "screenshot"},
    ],
)
def test_action_specific_mistakes_fail_before_approval(step: dict[str, Any]) -> None:
    with pytest.raises(ToolArgumentsError):
        executor().validate(call(step))


def test_wait_error_explains_correct_parameter_and_unit() -> None:
    with pytest.raises(ToolArgumentsError, match=r"wait_ms.*milliseconds"):
        executor().validate(call({"action": "wait", "time_seconds": 3}))


@pytest.mark.parametrize(
    "step",
    [
        {"action": "wait", "wait_ms": 3000},
        {"action": "click", "selector": "#details", "wait_ms": 0},
        {"action": "seek", "selector": "video", "time_seconds": 12},
        {"action": "screenshot", "destination": "neutral.png"},
    ],
)
def test_valid_steps_keep_existing_contract(step: dict[str, Any]) -> None:
    executor().validate(call(step))
