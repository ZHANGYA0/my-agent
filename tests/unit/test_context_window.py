from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import ModelInputItem, ModelRequest, ModelResponse, RunState
from my_agent.observability.opentelemetry import OpenTelemetryObservability
from my_agent.observability.protocol import Observability
from my_agent.observability.semantics import CONTEXT_SCOPE, CONTEXT_SPAN
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.invariants import validate_conversation_events
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import apply_run_event, reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "context-window"

    def __init__(self, responses: list[str]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(final_text=self.responses.pop(0))


class _SegmentCompactor:
    def __init__(self) -> None:
        self.inputs: list[list[ModelInputItem]] = []

    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        self.inputs.append(items)
        marker = f"segment-{len(self.inputs)}"
        return ContextCompactionResult(
            replacement=ModelInputItem.message("system", marker),
            summary={"goal": marker},
            prompt_version="segment-test-v1",
            compactor="segment-test",
        )


class _FailingCompactor(_SegmentCompactor):
    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        self.inputs.append(items)
        raise ValueError("deterministic segment failure")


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


def _build_runtime(
    tmp_path: Path,
    provider: _Provider,
    store: InMemoryEventStore,
    *,
    compactor: _SegmentCompactor | None = None,
    threshold: int = 8_000,
    history: int = 2,
    segment: int = 2,
    max_segments: int = 2,
    observability: Observability | None = None,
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
            compaction_threshold_tokens=threshold,
            conversation_history_max_messages=history,
            conversation_summary_segment_messages=segment,
            conversation_summary_max_segments=max_segments,
        ),
        observability=observability,
    )


@pytest.mark.asyncio
async def test_long_conversation_uses_raw_segments_once_and_bounded_summary_catalog(
    tmp_path: Path,
) -> None:
    provider = _Provider([f"answer-{index}" for index in range(1, 6)])
    compactor = _SegmentCompactor()
    store = InMemoryEventStore()
    runtime = _build_runtime(tmp_path, provider, store, compactor=compactor)
    service = AgentService(runtime, store)

    first = await service.start("question-1", model="test", instructions="safe")
    conversation_id = first.state.conversation_id
    assert conversation_id is not None
    latest = first
    for index in range(2, 6):
        latest = await service.follow_up(
            conversation_id,
            f"question-{index}",
            model="test",
            instructions="safe",
        )

    assert len(compactor.inputs) == 3
    assert all(
        item.context_origin == "original"
        for segment_input in compactor.inputs
        for item in segment_input
    )
    assert [[item.content for item in items] for items in compactor.inputs] == [
        ["question-1", "answer-1"],
        ["question-2", "answer-2"],
        ["question-3", "answer-3"],
    ]
    final_items = provider.requests[-1].items
    assert [(item.context_origin, item.content) for item in final_items] == [
        ("compacted_summary", "segment-2"),
        ("compacted_summary", "segment-3"),
        ("original", "question-4"),
        ("original", "answer-4"),
        ("original", "question-5"),
    ]
    conversation_events = await store.load_conversation(conversation_id)
    compacted = [
        event
        for event in conversation_events
        if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
    ]
    assert len(compacted) == 3
    assert all(
        event.payload["source"]["contains_summary"] is False
        and len(event.payload["source"]["message_event_ids"]) == 2
        and len(event.payload["source"]["sha256"]) == 64
        and event.payload["nesting_depth"] == 1
        for event in compacted
    )
    assert validate_conversation_events(conversation_events) == conversation_events
    assert latest.events[-1].type == EventType.RUN_COMPLETED


@pytest.mark.asyncio
async def test_context_window_drops_oldest_prior_items_to_token_threshold(
    tmp_path: Path,
) -> None:
    provider = _Provider(["x" * 500, "bounded"])
    store = InMemoryEventStore()
    runtime = _build_runtime(
        tmp_path,
        provider,
        store,
        threshold=100,
        history=20,
        segment=20,
        max_segments=0,
    )
    service = AgentService(runtime, store)
    first = await service.start("short", model="test", instructions="safe")
    assert first.state.conversation_id is not None

    second = await service.follow_up(
        first.state.conversation_id,
        "current",
        model="test",
        instructions="safe",
    )

    selected = next(
        event for event in second.events if event.type == EventType.CONTEXT_WINDOW_SELECTED
    )
    assert selected.payload["prior_items_available"] == 2
    assert selected.payload["prior_items_selected"] < 2
    assert selected.payload["dropped_items"] > 0
    assert "x" * 20 not in repr(selected.payload)
    assert all(item.content != "x" * 500 for item in provider.requests[-1].items)


@pytest.mark.asyncio
async def test_conversation_compaction_failure_uses_bounded_recent_raw_context(
    tmp_path: Path,
) -> None:
    provider = _Provider(["answer-1", "answer-2", "answer-3"])
    store = InMemoryEventStore()
    runtime = _build_runtime(
        tmp_path,
        provider,
        store,
        compactor=_FailingCompactor(),
    )
    service = AgentService(runtime, store)
    first = await service.start("question-1", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    await service.follow_up(
        first.state.conversation_id,
        "question-2",
        model="test",
        instructions="safe",
    )
    third = await service.follow_up(
        first.state.conversation_id,
        "question-3",
        model="test",
        instructions="safe",
    )

    failed = next(
        event for event in third.events if event.type == EventType.CONTEXT_COMPACTION_FAILED
    )
    assert failed.payload["scope"] == "conversation"
    assert failed.payload["fallback"] == "bounded_recent_raw_context"
    assert [(item.role, item.content) for item in provider.requests[-1].items] == [
        ("user", "question-2"),
        ("assistant", "answer-2"),
        ("user", "question-3"),
    ]
    assert third.events[-1].type == EventType.RUN_COMPLETED


@pytest.mark.asyncio
async def test_undo_invalidates_a_summary_without_deleting_its_event(tmp_path: Path) -> None:
    provider = _Provider(["answer-1", "answer-2", "answer-3", "after-undo"])
    compactor = _SegmentCompactor()
    store = InMemoryEventStore()
    runtime = _build_runtime(tmp_path, provider, store, compactor=compactor)
    service = AgentService(runtime, store)
    first = await service.start("question-1", model="test", instructions="safe")
    conversation_id = first.state.conversation_id
    assert conversation_id is not None
    await service.follow_up(conversation_id, "question-2", model="test", instructions="safe")
    third = await service.follow_up(
        conversation_id, "question-3", model="test", instructions="safe"
    )
    assert any(event.type == EventType.CONVERSATION_CONTEXT_COMPACTED for event in third.events)

    undo_run_id = uuid4()
    await store.append(
        undo_run_id,
        EventType.RUN_STARTED,
        {
            "input": "",
            "model": "test",
            "instructions": "safe",
            "operation": "undo",
            "undo_of_run_id": str(first.state.run_id),
        },
        expected_sequence=0,
        conversation_id=conversation_id,
        parent_run_id=third.state.run_id,
    )
    await store.append(
        undo_run_id,
        EventType.CONVERSATION_UNDO_APPLIED,
        {"target_run_id": str(first.state.run_id)},
        expected_sequence=1,
        conversation_id=conversation_id,
    )
    await store.append(
        undo_run_id,
        EventType.RUN_COMPLETED,
        {"output": "context undo applied"},
        expected_sequence=2,
        conversation_id=conversation_id,
    )

    followed = await service.follow_up(
        conversation_id,
        "question-4",
        model="test",
        instructions="safe",
    )

    visible = [item.content for item in provider.requests[-1].items]
    assert "segment-1" not in visible
    assert "question-1" not in visible
    assert "answer-1" not in visible
    assert any(
        event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
        for event in await store.load_conversation(conversation_id)
    )
    assert followed.state.status.value == "completed"


@pytest.mark.asyncio
async def test_runtime_replays_once_then_advances_projection_by_event_cursor(
    tmp_path: Path,
) -> None:
    provider = _Provider(["done"])
    store = _CountingStore()
    runtime = _build_runtime(tmp_path, provider, store)

    events = [event async for event in runtime.start("input", model="test", instructions="safe")]

    assert store.full_loads == 1
    assert store.incremental_loads >= 3
    rebuilt = reduce_run(events)
    incremental = RunState(run_id=events[0].run_id, conversation_id=events[0].conversation_id)
    for event in events:
        apply_run_event(incremental, event)
    assert incremental == rebuilt


@pytest.mark.asyncio
async def test_conversation_compaction_trace_exposes_scope_without_content(
    tmp_path: Path,
) -> None:
    exporter = InMemorySpanExporter()
    trace_provider = TracerProvider()
    trace_provider.add_span_processor(SimpleSpanProcessor(exporter))
    observability = OpenTelemetryObservability(trace_provider.get_tracer("context-window-test"))
    provider = _Provider(["PRIVATE-ONE", "PRIVATE-TWO", "PRIVATE-THREE"])
    store = InMemoryEventStore()
    runtime = _build_runtime(
        tmp_path,
        provider,
        store,
        compactor=_SegmentCompactor(),
        observability=observability,
    )
    service = AgentService(runtime, store)
    first = await service.start("PRIVATE-QUESTION-ONE", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    await service.follow_up(
        first.state.conversation_id,
        "PRIVATE-QUESTION-TWO",
        model="test",
        instructions="safe",
    )
    await service.follow_up(
        first.state.conversation_id,
        "PRIVATE-QUESTION-THREE",
        model="test",
        instructions="safe",
    )
    trace_provider.force_flush()

    span = next(
        span
        for span in exporter.get_finished_spans()
        if span.name == CONTEXT_SPAN
        and span.attributes
        and span.attributes.get(CONTEXT_SCOPE) == "conversation"
    )
    assert span.attributes and "PRIVATE" not in repr(dict(span.attributes))
    trace_provider.shutdown()
