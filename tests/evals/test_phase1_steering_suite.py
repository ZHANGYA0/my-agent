from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, ModelStreamEvent, RunStatus
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_events
from my_agent.storage.memory import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "steering-eval"

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = outputs
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="unused")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        output = self.outputs.pop(0)
        yield ModelStreamEvent.text_delta(output)
        yield ModelStreamEvent.completed(ModelResponse(final_text=output))


def _runtime(
    tmp_path: Path,
    provider: _Provider,
    store: InMemoryEventStore | None = None,
) -> tuple[AgentLoop, InMemoryEventStore]:
    event_store = store or InMemoryEventStore()
    registry = ToolRegistry()
    return (
        AgentLoop(
            provider=provider,
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=event_store,
            options=RunOptions(workspace=tmp_path),
        ),
        event_store,
    )


async def _advance_to_delta(stream: AsyncIterator[Any]) -> Any:
    started = await anext(stream)
    while (await anext(stream)).type != EventType.MESSAGE_DELTA:
        pass
    return started


@pytest.mark.asyncio
async def test_versioned_steering_cases(tmp_path: Path) -> None:
    case_path = Path(__file__).with_name("phase1_steering_cases.json")
    cases: list[dict[str, Any]] = json.loads(case_path.read_text(encoding="utf-8"))

    mid_provider = _Provider(["draft", "final"])
    mid_runtime, mid_store = _runtime(tmp_path, mid_provider)
    mid_stream = mid_runtime.start("initial", model="test", instructions="safe")
    mid_started = await _advance_to_delta(mid_stream)
    mid_request = await mid_runtime.steer(mid_started.run_id, "correct")
    _ = [event async for event in mid_stream]
    mid_events = await mid_store.load(mid_started.run_id)
    mid_applied = next(
        event for event in mid_events if event.type == EventType.STEERING_APPLIED
    )

    order_provider = _Provider(["draft", "final"])
    order_runtime, order_store = _runtime(tmp_path, order_provider)
    order_stream = order_runtime.start("initial", model="test", instructions="safe")
    order_started = await _advance_to_delta(order_stream)
    order_first = await order_runtime.steer(order_started.run_id, "first")
    order_second = await order_runtime.steer(order_started.run_id, "second")
    _ = [event async for event in order_stream]
    order_events = await order_store.load(order_started.run_id)
    order_applied = [
        event for event in order_events if event.type == EventType.STEERING_APPLIED
    ]

    recovery_provider = _Provider(["interrupted"])
    recovery_runtime, recovery_store = _runtime(tmp_path, recovery_provider)
    recovery_stream = recovery_runtime.start("initial", model="test", instructions="safe")
    recovery_started = await _advance_to_delta(recovery_stream)
    await recovery_runtime.steer(recovery_started.run_id, "recover")
    await recovery_stream.aclose()
    resumed_provider = _Provider(["resumed"])
    resumed_runtime, _ = _runtime(tmp_path, resumed_provider, recovery_store)
    resumed = [event async for event in resumed_runtime.recover(recovery_started.run_id)]

    results = {
        "mid_stream": mid_applied.payload["request_event_ids"] == [str(mid_request.id)]
        and reduce_events(mid_events).status == RunStatus.COMPLETED
        and mid_provider.requests[1].items[-1].content == "correct",
        "ordered_batch": len(order_applied) == 1
        and order_applied[0].payload["request_event_ids"]
        == [str(order_first.id), str(order_second.id)],
        "recovery": any(event.type == EventType.MODEL_FAILED for event in resumed)
        and any(event.type == EventType.STEERING_APPLIED for event in resumed)
        and resumed_provider.requests[0].items[-1].content == "recover",
    }
    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
