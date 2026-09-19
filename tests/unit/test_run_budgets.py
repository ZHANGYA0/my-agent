from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ApprovalDecision,
    ModelPricing,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    RiskLevel,
    RunBudget,
    RunStatus,
    TokenUsage,
    ToolCall,
    ToolSpec,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "budget"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)


class _ReasoningProvider(_Provider):
    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(reasoning_effort=True)


class _SlowProvider(_Provider):
    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        await asyncio.sleep(0.1)
        return self.responses.pop(0)


class _SlowTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(name="slow", description="slow", input_schema={"type": "object"})

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments, context
        await asyncio.sleep(0.1)
        return "finished"


class _ApprovalTool:
    def __init__(self) -> None:
        self.execution_count = 0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="approval",
            description="approval",
            input_schema={"type": "object"},
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments, context
        self.execution_count += 1
        return "executed"


def _runtime(
    tmp_path: Path,
    provider: _Provider,
    *,
    store: InMemoryEventStore | None = None,
    max_turns: int = 12,
    max_total_tokens: int | None = None,
    max_output_tokens_per_call: int | None = None,
    with_echo: bool = False,
) -> tuple[AgentLoop, InMemoryEventStore]:
    event_store = store or InMemoryEventStore()
    registry = ToolRegistry([EchoTool()] if with_echo else [])
    return (
        AgentLoop(
            provider=provider,
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=event_store,
            options=RunOptions(
                workspace=tmp_path,
                max_turns=max_turns,
                max_total_tokens=max_total_tokens,
                max_output_tokens_per_call=max_output_tokens_per_call,
            ),
        ),
        event_store,
    )


@pytest.mark.asyncio
async def test_output_budget_is_forwarded_to_provider_and_snapshotted(
    tmp_path: Path,
) -> None:
    provider = _Provider(
        [
            ModelResponse(
                final_text="done",
                usage=TokenUsage(input_tokens=4, output_tokens=2, total_tokens=6),
            )
        ]
    )
    runtime, _ = _runtime(tmp_path, provider, max_output_tokens_per_call=5)
    events = [event async for event in runtime.start("small", model="test", instructions="safe")]
    state = reduce_run(events)

    assert state.status == RunStatus.COMPLETED
    assert state.budget is not None
    assert state.budget.max_output_tokens_per_call == 5
    assert state.usage.total_tokens == 6
    assert provider.requests[0].max_output_tokens == 5


@pytest.mark.asyncio
async def test_total_token_preflight_stops_before_provider_call(tmp_path: Path) -> None:
    provider = _Provider([ModelResponse(final_text="must not run")])
    runtime, _ = _runtime(tmp_path, provider, max_total_tokens=1)
    events = [
        event
        async for event in runtime.start(
            "input larger than one token", model="test", instructions="safe"
        )
    ]

    assert provider.requests == []
    assert [event.type for event in events] == [
        EventType.RUN_STARTED,
        EventType.RUN_BUDGET_EXHAUSTED,
    ]
    assert events[1].payload["dimension"] == "total_tokens"
    assert events[1].sensitivity.value == "internal"


@pytest.mark.asyncio
async def test_budget_waits_for_started_tool_then_stops_before_next_model(
    tmp_path: Path,
) -> None:
    provider = _Provider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="budget-tool", name="echo", arguments={"text": "x"})],
                usage=TokenUsage(input_tokens=900, output_tokens=95, total_tokens=995),
            ),
            ModelResponse(final_text="must not run"),
        ]
    )
    runtime, _ = _runtime(tmp_path, provider, max_total_tokens=1_000, with_echo=True)
    events = [event async for event in runtime.start("tool", model="test", instructions="safe")]

    assert len(provider.requests) == 1
    assert any(event.type == EventType.TOOL_STARTED for event in events)
    tool_completed = next(event for event in events if event.type == EventType.TOOL_COMPLETED)
    exhausted = next(event for event in events if event.type == EventType.RUN_BUDGET_EXHAUSTED)
    assert tool_completed.sequence < exhausted.sequence
    assert events[-1].type == EventType.RUN_BUDGET_EXHAUSTED


@pytest.mark.asyncio
async def test_provider_overrun_is_recorded_before_user_visible_completion(
    tmp_path: Path,
) -> None:
    provider = _Provider(
        [
            ModelResponse(
                final_text="too large",
                usage=TokenUsage(input_tokens=2, output_tokens=9, total_tokens=11),
            )
        ]
    )
    runtime, _ = _runtime(tmp_path, provider, max_output_tokens_per_call=5)
    events = [event async for event in runtime.start("small", model="test", instructions="safe")]

    assert any(event.type == EventType.MODEL_COMPLETED for event in events)
    assert any(event.type == EventType.RUN_BUDGET_EXHAUSTED for event in events)
    assert all(event.type != EventType.MESSAGE_COMPLETED for event in events)
    assert events[-1].type == EventType.RUN_BUDGET_EXHAUSTED


@pytest.mark.asyncio
async def test_retry_keeps_source_budget_snapshot_across_runtime_change(
    tmp_path: Path,
) -> None:
    store = InMemoryEventStore()
    first_provider = _Provider([ModelResponse(final_text="first")])
    first_runtime, _ = _runtime(
        tmp_path,
        first_provider,
        store=store,
        max_output_tokens_per_call=7,
    )
    first = [
        event async for event in first_runtime.start("same", model="test", instructions="safe")
    ]

    retry_provider = _Provider([ModelResponse(final_text="retry")])
    retry_runtime, _ = _runtime(
        tmp_path,
        retry_provider,
        store=store,
        max_output_tokens_per_call=99,
    )
    retried = [event async for event in retry_runtime.retry(first[0].run_id)]

    assert reduce_run(retried).budget == reduce_run(first).budget
    assert retry_provider.requests[0].max_output_tokens == 7


@pytest.mark.asyncio
async def test_wall_time_interrupts_model_and_closes_correlation(tmp_path: Path) -> None:
    provider = _SlowProvider([ModelResponse(final_text="late")])
    runtime, _ = _runtime(tmp_path, provider)

    events = [
        event
        async for event in runtime.start(
            "slow",
            model="test",
            instructions="safe",
            budget=RunBudget(max_wall_time_seconds=0.02),
        )
    ]

    started = next(event for event in events if event.type == EventType.MODEL_STARTED)
    failed = next(event for event in events if event.type == EventType.MODEL_FAILED)
    assert failed.model_call_id == started.model_call_id
    assert events[-1].type == EventType.RUN_BUDGET_EXHAUSTED
    assert events[-1].payload["dimension"] == "wall_time_seconds"


@pytest.mark.asyncio
async def test_wall_time_waits_for_started_tool_before_stopping(tmp_path: Path) -> None:
    provider = _Provider(
        [ModelResponse(tool_calls=[ToolCall(call_id="slow-1", name="slow", arguments={})])]
    )
    store = InMemoryEventStore()
    registry = ToolRegistry([_SlowTool()])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
    )

    events = [
        event
        async for event in runtime.start(
            "tool",
            model="test",
            instructions="safe",
            budget=RunBudget(max_wall_time_seconds=0.05),
        )
    ]

    completed = next(event for event in events if event.type == EventType.TOOL_COMPLETED)
    exhausted = events[-1]
    assert exhausted.type == EventType.RUN_BUDGET_EXHAUSTED
    assert completed.sequence < exhausted.sequence
    assert exhausted.payload["dimension"] == "wall_time_seconds"


@pytest.mark.asyncio
async def test_expired_approval_cannot_start_a_new_tool_side_effect(tmp_path: Path) -> None:
    provider = _Provider(
        [ModelResponse(tool_calls=[ToolCall(call_id="approval-1", name="approval")])]
    )
    tool = _ApprovalTool()
    registry = ToolRegistry([tool])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
    )
    paused = [
        event
        async for event in runtime.start(
            "approval",
            model="test",
            instructions="safe",
            budget=RunBudget(max_wall_time_seconds=0.03),
        )
    ]
    await asyncio.sleep(0.05)

    resumed = [event async for event in runtime.resume(paused[0].run_id, ApprovalDecision.APPROVE)]

    assert tool.execution_count == 0
    assert all(event.type != EventType.TOOL_STARTED for event in resumed)
    assert resumed[0].type == EventType.TOOL_DENIED
    assert resumed[-1].payload["dimension"] == "wall_time_seconds"


@pytest.mark.asyncio
async def test_cost_budget_derives_output_cap_and_records_estimate(tmp_path: Path) -> None:
    provider = _Provider(
        [ModelResponse(final_text="ok", usage=TokenUsage(input_tokens=2, output_tokens=2))]
    )
    runtime, _ = _runtime(tmp_path, provider)
    pricing = ModelPricing(
        version="test-v1",
        input_usd_per_million_tokens=Decimal(0),
        output_usd_per_million_tokens=Decimal(1_000_000),
    )

    events = [
        event
        async for event in runtime.start(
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
    state = reduce_run(events)

    assert provider.requests[0].max_output_tokens == 3
    assert state.status == RunStatus.COMPLETED
    assert state.estimated_cost_usd == Decimal(2)
    completed = next(event for event in events if event.type == EventType.MODEL_COMPLETED)
    assert completed.payload["estimated_cost_usd"] == "2"


@pytest.mark.asyncio
async def test_cost_overrun_stops_before_user_visible_completion(tmp_path: Path) -> None:
    provider = _Provider(
        [ModelResponse(final_text="too costly", usage=TokenUsage(output_tokens=5))]
    )
    runtime, _ = _runtime(tmp_path, provider)
    pricing = ModelPricing(
        version="test-v1",
        input_usd_per_million_tokens=Decimal(0),
        output_usd_per_million_tokens=Decimal(1_000_000),
    )

    events = [
        event
        async for event in runtime.start(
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

    assert events[-1].payload["dimension"] == "cost_usd"
    assert all(event.type != EventType.MESSAGE_COMPLETED for event in events)


@pytest.mark.asyncio
async def test_reasoning_is_rejected_before_unsupported_provider_call(tmp_path: Path) -> None:
    provider = _Provider([ModelResponse(final_text="must not run")])
    runtime, _ = _runtime(tmp_path, provider)

    events = [
        event
        async for event in runtime.start(
            "reason",
            model="test",
            instructions="safe",
            budget=RunBudget(reasoning_effort="high"),
        )
    ]

    assert provider.requests == []
    assert events[-1].payload["dimension"] == "reasoning_capability"
    assert all(event.type != EventType.TURN_STARTED for event in events)


@pytest.mark.asyncio
async def test_reasoning_is_forwarded_when_capability_is_snapshotted(tmp_path: Path) -> None:
    provider = _ReasoningProvider([ModelResponse(final_text="ok")])
    runtime, _ = _runtime(tmp_path, provider)

    events = [
        event
        async for event in runtime.start(
            "reason",
            model="test",
            instructions="safe",
            budget=RunBudget(reasoning_effort="low"),
        )
    ]

    assert reduce_run(events).status == RunStatus.COMPLETED
    assert provider.requests[0].reasoning_effort == "low"


@pytest.mark.asyncio
async def test_repeated_identical_tool_call_stops_before_third_execution(tmp_path: Path) -> None:
    provider = _Provider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(call_id=f"repeat-{index}", name="echo", arguments={"text": "x"})
                ]
            )
            for index in range(3)
        ]
    )
    runtime, _ = _runtime(tmp_path, provider, with_echo=True)

    events = [
        event
        async for event in runtime.start(
            "repeat",
            model="test",
            instructions="safe",
            budget=RunBudget(max_repeated_tool_calls=3),
        )
    ]

    assert len(provider.requests) == 3
    assert sum(event.type == EventType.TOOL_STARTED for event in events) == 2
    assert events[-1].payload == {
        "dimension": "repeated_tool_calls",
        "limit": 3,
        "observed": 3,
    }
