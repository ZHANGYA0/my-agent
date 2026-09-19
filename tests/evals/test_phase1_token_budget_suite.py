from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, TokenUsage, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "budget-eval"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)


def _runtime(
    tmp_path: Path,
    provider: _Provider,
    *,
    max_total: int | None = None,
    max_output: int | None = None,
    with_echo: bool = False,
) -> AgentLoop:
    registry = ToolRegistry([EchoTool()] if with_echo else [])
    return AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(
            workspace=tmp_path,
            max_total_tokens=max_total,
            max_output_tokens_per_call=max_output,
        ),
    )


@pytest.mark.asyncio
async def test_versioned_token_budget_cases(tmp_path: Path) -> None:
    case_path = Path(__file__).with_name("phase1_token_budget_cases.json")
    cases: list[dict[str, Any]] = json.loads(case_path.read_text(encoding="utf-8"))

    preflight_provider = _Provider([ModelResponse(final_text="unused")])
    preflight = [
        event
        async for event in _runtime(tmp_path, preflight_provider, max_total=1).start(
            "too large", model="test", instructions="safe"
        )
    ]

    overrun_provider = _Provider(
        [
            ModelResponse(
                final_text="oversized",
                usage=TokenUsage(input_tokens=2, output_tokens=8, total_tokens=10),
            )
        ]
    )
    overrun = [
        event
        async for event in _runtime(tmp_path, overrun_provider, max_output=3).start(
            "small", model="test", instructions="safe"
        )
    ]

    tool_provider = _Provider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="budget-eval", name="echo", arguments={"text": "x"})],
                usage=TokenUsage(input_tokens=900, output_tokens=95, total_tokens=995),
            )
        ]
    )
    tool_events = [
        event
        async for event in _runtime(tmp_path, tool_provider, max_total=1_000, with_echo=True).start(
            "tool", model="test", instructions="safe"
        )
    ]
    tool_completed = next(event for event in tool_events if event.type == EventType.TOOL_COMPLETED)
    tool_budget = next(
        event for event in tool_events if event.type == EventType.RUN_BUDGET_EXHAUSTED
    )

    results = {
        "preflight": preflight_provider.requests == []
        and preflight[-1].type == EventType.RUN_BUDGET_EXHAUSTED
        and preflight[-1].sensitivity.value == "internal",
        "output_cap": overrun_provider.requests[0].max_output_tokens == 3
        and overrun[-1].type == EventType.RUN_BUDGET_EXHAUSTED
        and all(event.type != EventType.MESSAGE_COMPLETED for event in overrun),
        "tool_safe_point": len(tool_provider.requests) == 1
        and tool_completed.sequence < tool_budget.sequence
        and tool_events[-1].type == EventType.RUN_BUDGET_EXHAUSTED,
    }
    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
