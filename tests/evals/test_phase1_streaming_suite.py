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


class _StreamingProvider:
    name = "stream-eval"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="unused")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        yield ModelStreamEvent.text_delta("alpha")
        yield ModelStreamEvent.text_delta("beta")
        yield ModelStreamEvent.completed(ModelResponse(final_text="alphabeta"))


class _LegacyProvider:
    name = "legacy-eval"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="fallback")


def _runtime(tmp_path: Path, provider: Any) -> tuple[AgentLoop, InMemoryEventStore]:
    store = InMemoryEventStore()
    registry = ToolRegistry()
    return (
        AgentLoop(
            provider=provider,
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=store,
            options=RunOptions(workspace=tmp_path),
        ),
        store,
    )


@pytest.mark.asyncio
async def test_versioned_streaming_cases(tmp_path: Path) -> None:
    case_path = Path(__file__).with_name("phase1_streaming_cases.json")
    cases: list[dict[str, Any]] = json.loads(case_path.read_text(encoding="utf-8"))

    runtime, _ = _runtime(tmp_path, _StreamingProvider())
    completed = [
        event async for event in runtime.start("stream", model="test", instructions="safe")
    ]
    deltas = [
        str(event.payload["delta"])
        for event in completed
        if event.type == EventType.MESSAGE_DELTA
    ]

    cancel_runtime, cancel_store = _runtime(tmp_path, _StreamingProvider())
    stream = cancel_runtime.start("cancel", model="test", instructions="safe")
    started = await anext(stream)
    await anext(stream)
    await anext(stream)
    first_delta = await anext(stream)
    await cancel_runtime.cancel(started.run_id)
    _ = [event async for event in stream]
    cancelled_events = await cancel_store.load(started.run_id)
    cancelled_state = reduce_events(cancelled_events)

    fallback_runtime, _ = _runtime(tmp_path, _LegacyProvider())
    fallback = [
        event
        async for event in fallback_runtime.start(
            "fallback", model="test", instructions="safe"
        )
    ]

    results = {
        "delta_order": "".join(deltas) == "alphabeta",
        "cancel_safe_point": first_delta.payload["delta"] == "alpha"
        and cancelled_state.status == RunStatus.CANCELLED
        and all(event.payload.get("delta") != "beta" for event in cancelled_events),
        "fallback": any(event.type == EventType.MESSAGE_DELTA for event in fallback)
        and fallback[-1].type == EventType.RUN_COMPLETED,
    }
    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
