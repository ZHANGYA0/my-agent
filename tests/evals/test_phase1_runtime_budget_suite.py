from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelPricing,
    ModelRequest,
    ModelResponse,
    RunBudget,
    TokenUsage,
    ToolCall,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "runtime-budget-eval"

    def __init__(self, responses: list[ModelResponse], *, delay: float = 0) -> None:
        self.responses = responses
        self.delay = delay
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.responses.pop(0)


def _runtime(tmp_path: Path, provider: _Provider, *, with_echo: bool = False) -> AgentLoop:
    registry = ToolRegistry([EchoTool()] if with_echo else [])
    return AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
    )


@pytest.mark.asyncio
async def test_versioned_runtime_budget_cases(tmp_path: Path) -> None:
    cases: list[dict[str, Any]] = json.loads(
        Path(__file__).with_name("phase1_runtime_budget_cases.json").read_text(encoding="utf-8")
    )

    wall_provider = _Provider([ModelResponse(final_text="late")], delay=0.1)
    wall = [
        event
        async for event in _runtime(tmp_path, wall_provider).start(
            "wall",
            model="test",
            instructions="safe",
            budget=RunBudget(max_wall_time_seconds=0.02),
        )
    ]

    pricing = ModelPricing(
        version="eval-v1",
        input_usd_per_million_tokens=Decimal(0),
        output_usd_per_million_tokens=Decimal(1_000_000),
    )
    cost_provider = _Provider([ModelResponse(final_text="ok", usage=TokenUsage(output_tokens=2))])
    cost = [
        event
        async for event in _runtime(tmp_path, cost_provider).start(
            "cost",
            model="test",
            instructions="safe",
            budget=RunBudget(
                max_output_tokens_per_call=10,
                max_cost_usd=Decimal(3),
                pricing=pricing,
            ),
        )
    ]

    reasoning_provider = _Provider([ModelResponse(final_text="unused")])
    reasoning = [
        event
        async for event in _runtime(tmp_path, reasoning_provider).start(
            "PRIVATE-REASONING-PROMPT",
            model="test",
            instructions="safe",
            budget=RunBudget(reasoning_effort="high"),
        )
    ]

    repeated_provider = _Provider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(call_id=f"repeat-{index}", name="echo", arguments={"text": "x"})
                ]
            )
            for index in range(3)
        ]
    )
    repeated = [
        event
        async for event in _runtime(tmp_path, repeated_provider, with_echo=True).start(
            "repeat",
            model="test",
            instructions="safe",
            budget=RunBudget(max_repeated_tool_calls=3, repetition_policy_version="legacy"),
        )
    ]

    current_provider = _Provider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id=f"poll-{i}", name="echo", arguments={"text": "x"})]
            )
            for i in range(7)
        ]
        + [ModelResponse(final_text="Still waiting.")]
    )
    current = [
        event
        async for event in _runtime(tmp_path, current_provider, with_echo=True).start(
            "repeat", model="test", instructions="safe"
        )
    ]
    hint_rounds = [
        event.payload["observations"][0]["consecutive_rounds"]
        for event in current
        if event.type == EventType.RUNTIME_REPETITION_HINT
    ]

    model_started = next(event for event in wall if event.type == EventType.MODEL_STARTED)
    model_failed = next(event for event in wall if event.type == EventType.MODEL_FAILED)
    results = {
        "wall_time": wall[-1].payload["dimension"] == "wall_time_seconds"
        and model_started.model_call_id == model_failed.model_call_id
        and model_failed.sequence < wall[-1].sequence,
        "cost": cost_provider.requests[0].max_output_tokens == 3
        and next(event for event in cost if event.type == EventType.MODEL_COMPLETED).payload[
            "estimated_cost_usd"
        ]
        == "2",
        "reasoning": reasoning_provider.requests == []
        and reasoning[-1].payload["dimension"] == "reasoning_capability"
        and "PRIVATE" not in repr(reasoning[-1].payload),
        "no_progress": len(repeated_provider.requests) == 3
        and sum(event.type == EventType.TOOL_STARTED for event in repeated) == 2
        and repeated[-1].payload["dimension"] == "repeated_tool_calls",
        "repetition_handoff": hint_rounds == [3, 6]
        and sum(event.type == EventType.TOOL_STARTED for event in current) == 6
        and len(current_provider.requests) == 8
        and not current_provider.requests[-1].tools
        and current[-1].type == EventType.RUN_COMPLETED
        and current[-1].payload["completion"] == "handoff",
    }

    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
