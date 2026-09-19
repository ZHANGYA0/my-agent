from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.domain.models import ModelRequest, ModelResponse, ModelStreamEvent, RunStatus
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_conversation, reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class SequencedStreamingProvider:
    name = "steering-stream"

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


class CompletionRaceStore(InMemoryEventStore):
    def __init__(self) -> None:
        super().__init__()
        self.injected = False

    async def append(
        self,
        run_id: UUID,
        event_type: EventType,
        payload: dict[str, Any],
        *,
        expected_sequence: int | None = None,
        conversation_id: UUID | None = None,
        parent_run_id: UUID | None = None,
        parent_event_id: UUID | None = None,
        model_call_id: UUID | None = None,
        approval_id: UUID | None = None,
        artifact_id: str | None = None,
        sensitivity: SensitivityLevel | None = None,
    ) -> AgentEvent:
        if event_type == EventType.RUN_COMPLETED and not self.injected:
            self.injected = True
            await super().append(
                run_id,
                EventType.STEERING_REQUESTED,
                {"input": "won completion race"},
                expected_sequence=expected_sequence,
                conversation_id=conversation_id,
            )
        return await super().append(
            run_id,
            event_type,
            payload,
            expected_sequence=expected_sequence,
            conversation_id=conversation_id,
            parent_run_id=parent_run_id,
            parent_event_id=parent_event_id,
            model_call_id=model_call_id,
            approval_id=approval_id,
            artifact_id=artifact_id,
            sensitivity=sensitivity,
        )


def build_runtime(
    tmp_path: Path,
    provider: SequencedStreamingProvider,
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


@pytest.mark.asyncio
async def test_steering_applies_after_current_model_turn_and_continues_run(
    tmp_path: Path,
) -> None:
    provider = SequencedStreamingProvider(["draft", "revised"])
    runtime, store = build_runtime(tmp_path, provider)
    stream = runtime.start("initial", model="test", instructions="safe")
    emitted = []
    while True:
        event = await anext(stream)
        emitted.append(event)
        if event.type == EventType.MESSAGE_DELTA:
            break

    requested = await runtime.steer(emitted[0].run_id, "change direction")
    emitted.extend([event async for event in stream])
    events = await store.load(emitted[0].run_id)
    state = reduce_run(events)

    applied = next(event for event in events if event.type == EventType.STEERING_APPLIED)
    first_message = next(event for event in events if event.type == EventType.MESSAGE_COMPLETED)
    assert requested.sensitivity == SensitivityLevel.SENSITIVE
    assert applied.sensitivity == SensitivityLevel.INTERNAL
    assert applied.payload["request_event_ids"] == [str(requested.id)]
    assert "change direction" not in applied.model_dump_json()
    assert first_message.sequence < applied.sequence
    assert state.status == RunStatus.COMPLETED
    assert state.output == "revised"
    assert state.pending_steering == []
    assert [item.content for item in provider.requests[1].items[-2:]] == [
        "draft",
        "change direction",
    ]

    conversation = reduce_conversation(events)
    assert [message.content for message in conversation.messages] == [
        "initial",
        "draft",
        "change direction",
        "revised",
    ]


@pytest.mark.asyncio
async def test_multiple_steering_requests_are_applied_once_in_event_order(
    tmp_path: Path,
) -> None:
    provider = SequencedStreamingProvider(["draft", "final"])
    runtime, store = build_runtime(tmp_path, provider)
    stream = runtime.start("initial", model="test", instructions="safe")
    started = await anext(stream)
    while (await anext(stream)).type != EventType.MESSAGE_DELTA:
        pass

    first = await runtime.steer(started.run_id, "first correction")
    second = await runtime.steer(started.run_id, "second correction")
    _ = [event async for event in stream]
    events = await store.load(started.run_id)
    applied = [event for event in events if event.type == EventType.STEERING_APPLIED]

    assert len(applied) == 1
    assert applied[0].payload["request_event_ids"] == [str(first.id), str(second.id)]
    assert [item.content for item in provider.requests[1].items[-3:]] == [
        "draft",
        "first correction",
        "second correction",
    ]


@pytest.mark.asyncio
async def test_recovery_replays_pending_steering_after_interrupted_model(
    tmp_path: Path,
) -> None:
    first_provider = SequencedStreamingProvider(["interrupted"])
    first_runtime, store = build_runtime(tmp_path, first_provider)
    stream = first_runtime.start("initial", model="test", instructions="safe")
    started = await anext(stream)
    while (await anext(stream)).type != EventType.MESSAGE_DELTA:
        pass
    requested = await first_runtime.steer(started.run_id, "recover with this")
    await stream.aclose()

    recovered_provider = SequencedStreamingProvider(["recovered"])
    recovered_runtime, _ = build_runtime(tmp_path, recovered_provider, store)
    recovered = [event async for event in recovered_runtime.recover(started.run_id)]
    events = await store.load(started.run_id)

    assert any(event.type == EventType.MODEL_FAILED for event in recovered)
    assert any(
        event.type == EventType.STEERING_APPLIED
        and event.payload["request_event_ids"] == [str(requested.id)]
        for event in recovered
    )
    assert reduce_run(events).status == RunStatus.COMPLETED
    assert recovered_provider.requests[0].items[-1].content == "recover with this"


@pytest.mark.asyncio
async def test_steering_rejects_empty_and_terminal_runs(tmp_path: Path) -> None:
    provider = SequencedStreamingProvider(["done"])
    runtime, _ = build_runtime(tmp_path, provider)
    completed = [
        event async for event in runtime.start("initial", model="test", instructions="safe")
    ]

    with pytest.raises(ValueError, match="cannot be empty"):
        await runtime.steer(completed[0].run_id, "   ")
    with pytest.raises(ValueError, match="cannot accept steering"):
        await runtime.steer(completed[0].run_id, "too late")


@pytest.mark.asyncio
async def test_steering_wins_atomic_race_with_run_completion(tmp_path: Path) -> None:
    provider = SequencedStreamingProvider(["stale", "revised"])
    store = CompletionRaceStore()
    runtime, _ = build_runtime(tmp_path, provider, store)

    emitted = [event async for event in runtime.start("initial", model="test", instructions="safe")]
    state = reduce_run(await store.load(emitted[0].run_id))

    assert store.injected is True
    assert state.status == RunStatus.COMPLETED
    assert state.output == "revised"
    assert any(event.type == EventType.STEERING_APPLIED for event in emitted)
    assert provider.requests[1].items[-1].content == "won completion race"
