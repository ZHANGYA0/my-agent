from __future__ import annotations

from pathlib import Path

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelRequest,
    ModelResponse,
    RunStatus,
    TokenUsage,
    ToolCall,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_events
from my_agent.storage.memory import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "budget"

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
    state = reduce_events(events)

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

    assert reduce_events(retried).budget == reduce_events(first).budget
    assert retry_provider.requests[0].max_output_tokens == 7
