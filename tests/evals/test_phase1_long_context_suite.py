from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import ModelInputItem, ModelRequest, ModelResponse, RunState
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import apply_run_event, reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "candidate-model"

    def __init__(self, responses: list[str]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(final_text=self.responses.pop(0))


class _Compactor:
    def __init__(self) -> None:
        self.inputs: list[list[ModelInputItem]] = []

    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        self.inputs.append(items)
        fact = items[0].content or "missing"
        return ContextCompactionResult(
            replacement=ModelInputItem.message("system", f"retained:{fact}"),
            summary={"important_facts": [fact]},
            prompt_version="eval-segment-v1",
            compactor="incumbent-model",
        )


class _CountingStore(InMemoryEventStore):
    def __init__(self) -> None:
        super().__init__()
        self.full_loads = 0
        self.incremental_loads = 0

    async def load(self, run_id: Any) -> list[AgentEvent]:
        self.full_loads += 1
        return await super().load(run_id)

    async def load_after(self, run_id: Any, sequence: int) -> list[AgentEvent]:
        self.incremental_loads += 1
        return await super().load_after(run_id, sequence)


def _runtime(
    tmp_path: Path,
    provider: _Provider,
    store: InMemoryEventStore,
    compactor: _Compactor | None,
) -> AgentLoop:
    registry = ToolRegistry([])
    return AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        context_compactor=compactor,
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(
            workspace=tmp_path,
            context_management_v2=False,
            conversation_history_max_messages=2,
            conversation_summary_segment_messages=2,
            conversation_summary_max_segments=2,
        ),
    )


@pytest.mark.asyncio
async def test_versioned_long_context_cases(tmp_path: Path) -> None:
    cases: list[dict[str, Any]] = json.loads(
        Path(__file__).with_name("phase1_long_context_cases.json").read_text(encoding="utf-8")
    )
    provider = _Provider([f"answer-{index}" for index in range(1, 6)])
    compactor = _Compactor()
    store = InMemoryEventStore()
    service = AgentService(_runtime(tmp_path, provider, store, compactor), store)
    first = await service.start("FACT-ONE", model="first-model", instructions="SAFE-RULE")
    assert first.state.conversation_id is not None
    latest = first
    for index in range(2, 6):
        latest = await service.follow_up(
            first.state.conversation_id,
            f"question-{index}",
            model="candidate-model",
            instructions="SAFE-RULE",
        )
    conversation_events = await store.load_conversation(first.state.conversation_id)
    summaries = [
        event
        for event in conversation_events
        if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
    ]
    window = next(
        event for event in latest.events if event.type == EventType.CONTEXT_WINDOW_SELECTED
    )

    counting_store = _CountingStore()
    cursor_events = [
        event
        async for event in _runtime(
            tmp_path, _Provider(["cursor-done"]), counting_store, None
        ).start("cursor", model="test", instructions="safe")
    ]
    incremental = RunState(
        run_id=cursor_events[0].run_id,
        conversation_id=cursor_events[0].conversation_id,
    )
    for event in cursor_events:
        apply_run_event(incremental, event)

    results = {
        "segmented_summary": len(summaries) == 3
        and all(
            item.context_origin == "original"
            for compaction_input in compactor.inputs
            for item in compaction_input
        )
        and all(
            event.payload["source"]["contains_summary"] is False
            and len(event.payload["source"]["sha256"]) == 64
            for event in summaries
        ),
        "bounded_window": len(provider.requests[-1].items) == 5
        and window.payload["prior_items_selected"] == 4
        and window.payload["summary_segments_selected"] == 2
        and "FACT-ONE" not in repr(window.payload),
        "incremental_replay": counting_store.full_loads == 1
        and counting_store.incremental_loads >= 3
        and incremental == reduce_run(cursor_events),
        "model_switch_drift": compactor.inputs[0][0].content == "FACT-ONE"
        and provider.requests[2].model == "candidate-model"
        and provider.requests[2].items[0].role == "user"
        and provider.requests[2].items[0].context_origin == "compacted_summary"
        and "FACT-ONE" in (provider.requests[2].items[0].content or ""),
    }

    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
