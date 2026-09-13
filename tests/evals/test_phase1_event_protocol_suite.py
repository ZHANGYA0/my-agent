from __future__ import annotations

import json
from itertools import pairwise
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.domain.models import ModelRequest, ModelResponse
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_conversation
from my_agent.storage.memory import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "event-protocol-eval"

    def __init__(self) -> None:
        self._responses = iter(["ack", "answer"])

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text=next(self._responses))


def _load_cases() -> list[dict[str, Any]]:
    path = Path(__file__).with_name("phase1_event_protocol_cases.json")
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_versioned_event_protocol_cases(tmp_path: Path) -> None:
    cases = _load_cases()
    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)

    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=_Provider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
    )
    service = AgentService(runtime, store)
    first = await service.start("first", model="test", instructions="safe")
    conversation_id = first.state.conversation_id
    assert conversation_id is not None
    second = await service.follow_up(
        conversation_id, "second", model="test", instructions="safe"
    )

    results: dict[str, bool] = {}
    results["new_run"] = (
        first.events[0].parent_event_id is None
        and all(
            current.parent_event_id == previous.id
            for previous, current in pairwise(first.events)
        )
        and all(
            event.sensitivity == SensitivityLevel.SENSITIVE
            for event in first.events
            if event.type
            in {
                EventType.RUN_STARTED,
                EventType.MODEL_COMPLETED,
                EventType.MESSAGE_COMPLETED,
                EventType.RUN_COMPLETED,
            }
        )
    )
    conversation_events = await store.load_conversation(conversation_id)
    projection = reduce_conversation(conversation_events, conversation_id=conversation_id)
    results["follow_up"] = (
        second.events[0].parent_event_id == first.events[-1].id
        and all(
            current.parent_event_id == previous.id
            for previous, current in pairwise(second.events)
        )
        and len(projection.runs) == 2
    )
    legacy = AgentEvent.model_validate(
        {
            "id": str(uuid4()),
            "run_id": str(uuid4()),
            "sequence": 1,
            "type": "run.started",
            "payload": {"input": "legacy", "model": "test", "instructions": "safe"},
            "occurred_at": "2026-01-01T00:00:00Z",
            "schema_version": 1,
        }
    )
    results["legacy_read"] = (
        legacy.parent_event_id is None
        and legacy.sensitivity == SensitivityLevel.SENSITIVE
    )

    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
