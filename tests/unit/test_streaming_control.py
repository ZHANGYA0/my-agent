from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType, SensitivityLevel
from my_agent.domain.models import ModelRequest, ModelResponse, ModelStreamEvent, RunStatus
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class StreamingProvider:
    name = "streaming"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="unused")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        yield ModelStreamEvent.text_delta("first ")
        yield ModelStreamEvent.text_delta("second")
        yield ModelStreamEvent.completed(ModelResponse(final_text="first second"))


class StalledStreamingProvider(StreamingProvider):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        yield ModelStreamEvent.text_delta("visible")
        await asyncio.Event().wait()


class ManyTinyDeltasProvider(StreamingProvider):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        for _ in range(5_000):
            yield ModelStreamEvent.reasoning_delta("x")
        yield ModelStreamEvent.text_delta("answer")
        yield ModelStreamEvent.completed(ModelResponse(reasoning="x" * 5_000, final_text="answer"))


class TransientAfterReasoningProvider(StreamingProvider):
    error_kind = ProviderErrorKind.TRANSIENT

    def __init__(self) -> None:
        self.calls = 0

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        self.calls += 1
        if self.calls == 1:
            yield ModelStreamEvent.reasoning_delta("unfinished reasoning")
            raise ModelProviderError(
                "ReadError: stream interrupted",
                kind=self.error_kind,
                retryable=True,
                attempts=1,
            )
        yield ModelStreamEvent.text_delta("recovered")
        yield ModelStreamEvent.completed(ModelResponse(final_text="recovered"))


class TransientAfterTextProvider(TransientAfterReasoningProvider):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        self.calls += 1
        yield ModelStreamEvent.text_delta("visible prefix")
        raise ModelProviderError(
            "ReadError: stream interrupted",
            kind=self.error_kind,
            retryable=True,
            attempts=1,
        )


class RepeatedTransientProvider(TransientAfterReasoningProvider):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        self.calls += 1
        yield ModelStreamEvent.reasoning_delta("unfinished reasoning")
        raise ModelProviderError(
            "ReadError: stream interrupted",
            kind=self.error_kind,
            retryable=True,
            attempts=1,
        )


def build_runtime(
    tmp_path: Path, provider: Any | None = None
) -> tuple[AgentLoop, InMemoryEventStore]:
    store = InMemoryEventStore()
    registry = ToolRegistry()
    return (
        AgentLoop(
            provider=provider or StreamingProvider(),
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
async def test_runtime_persists_text_deltas_before_completed_message(tmp_path: Path) -> None:
    runtime, store = build_runtime(tmp_path)
    emitted = [event async for event in runtime.start("stream", model="test", instructions="safe")]
    deltas = [event for event in emitted if event.type == EventType.MESSAGE_DELTA]

    assert [event.payload["delta"] for event in deltas] == ["first ", "second"]
    assert all(event.sensitivity == SensitivityLevel.SENSITIVE for event in deltas)
    assert emitted.index(deltas[-1]) < next(
        index for index, event in enumerate(emitted) if event.type == EventType.MESSAGE_COMPLETED
    )
    state = reduce_run(await store.load(emitted[0].run_id))
    assert state.partial_output == "first second"
    assert state.output == "first second"


class ReasoningStreamingProvider(StreamingProvider):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        yield ModelStreamEvent.reasoning_delta("chain ")
        yield ModelStreamEvent.text_delta("answer")
        yield ModelStreamEvent.completed(ModelResponse(reasoning="chain ", final_text="answer"))


@pytest.mark.asyncio
async def test_reasoning_deltas_are_persisted_without_polluting_partial_output(
    tmp_path: Path,
) -> None:
    runtime, store = build_runtime(tmp_path, ReasoningStreamingProvider())
    emitted = [event async for event in runtime.start("stream", model="test", instructions="safe")]
    deltas = [event for event in emitted if event.type == EventType.MESSAGE_DELTA]

    assert [event.payload.get("kind") for event in deltas] == ["reasoning", None]
    assert [event.payload["delta"] for event in deltas] == ["chain ", "answer"]
    state = reduce_run(await store.load(emitted[0].run_id))
    assert state.partial_output == "answer"
    assert state.output == "answer"
    assert any(item.kind == "reasoning" and item.content == "chain " for item in state.items)


@pytest.mark.asyncio
async def test_tiny_stream_deltas_are_batched_without_losing_text(tmp_path: Path) -> None:
    runtime, store = build_runtime(tmp_path, ManyTinyDeltasProvider())
    emitted = [event async for event in runtime.start("stream", model="test", instructions="safe")]
    deltas = [event for event in emitted if event.type == EventType.MESSAGE_DELTA]

    assert len(deltas) < 100
    assert (
        "".join(
            str(event.payload["delta"])
            for event in deltas
            if event.payload.get("kind") == "reasoning"
        )
        == "x" * 5_000
    )
    assert (
        "".join(
            str(event.payload["delta"])
            for event in deltas
            if event.payload.get("kind") != "reasoning"
        )
        == "answer"
    )
    state = reduce_run(await store.load(emitted[0].run_id))
    assert state.status == RunStatus.COMPLETED
    assert state.output == "answer"


@pytest.mark.asyncio
@pytest.mark.parametrize("error_kind", [ProviderErrorKind.TRANSIENT, ProviderErrorKind.TIMEOUT])
async def test_transient_error_after_reasoning_retries_one_logical_turn(
    tmp_path: Path,
    error_kind: ProviderErrorKind,
) -> None:
    provider = TransientAfterReasoningProvider()
    provider.error_kind = error_kind
    runtime, store = build_runtime(tmp_path, provider)
    emitted = [event async for event in runtime.start("retry", model="test", instructions="safe")]
    state = reduce_run(await store.load(emitted[0].run_id))

    assert state.status == RunStatus.COMPLETED
    assert state.output == "recovered"
    assert state.partial_output == "recovered"
    assert provider.calls == 2
    assert sum(event.type == EventType.MODEL_FAILED for event in emitted) == 1
    assert any(
        event.type == EventType.TURN_COMPLETED and event.payload.get("outcome") == "transient_retry"
        for event in emitted
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("error_kind", [ProviderErrorKind.TRANSIENT, ProviderErrorKind.TIMEOUT])
async def test_transient_error_after_text_does_not_replay_visible_output(
    tmp_path: Path,
    error_kind: ProviderErrorKind,
) -> None:
    provider = TransientAfterTextProvider()
    provider.error_kind = error_kind
    runtime, store = build_runtime(tmp_path, provider)
    emitted = [
        event async for event in runtime.start("no retry", model="test", instructions="safe")
    ]
    state = reduce_run(await store.load(emitted[0].run_id))

    assert state.status == RunStatus.FAILED
    assert state.partial_output == "visible prefix"
    assert provider.calls == 1
    assert not any(event.payload.get("outcome") == "transient_retry" for event in emitted)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_kind", [ProviderErrorKind.TRANSIENT, ProviderErrorKind.TIMEOUT])
async def test_transient_reasoning_retry_is_bounded_to_one_extra_attempt(
    tmp_path: Path,
    error_kind: ProviderErrorKind,
) -> None:
    provider = RepeatedTransientProvider()
    provider.error_kind = error_kind
    runtime, store = build_runtime(tmp_path, provider)
    emitted = [event async for event in runtime.start("bounded", model="test", instructions="safe")]
    state = reduce_run(await store.load(emitted[0].run_id))

    assert state.status == RunStatus.FAILED
    assert provider.calls == 2
    assert sum(event.type == EventType.MODEL_FAILED for event in emitted) == 2
    assert sum(event.payload.get("outcome") == "transient_retry" for event in emitted) == 1


@pytest.mark.asyncio
async def test_cancel_stops_stream_at_next_delta_safe_point(tmp_path: Path) -> None:
    runtime, store = build_runtime(tmp_path)
    stream = runtime.start("cancel", model="test", instructions="safe")
    started = await anext(stream)
    assert (await anext(stream)).type == EventType.CONTEXT_WINDOW_SELECTED
    assert (await anext(stream)).type == EventType.TURN_STARTED
    assert (await anext(stream)).type == EventType.MODEL_STARTED
    first_delta = await anext(stream)
    assert first_delta.payload["delta"] == "first "

    cancelled = await runtime.cancel(started.run_id)
    repeated = await runtime.cancel(started.run_id)
    remaining = [event async for event in stream]

    assert cancelled.id == repeated.id
    assert remaining == []
    events = await store.load(started.run_id)
    assert events[-1].type == EventType.RUN_CANCELLED
    assert sum(event.type == EventType.RUN_CANCELLED for event in events) == 1
    assert all(event.payload.get("delta") != "second" for event in events)
    state = reduce_run(events)
    assert state.status == RunStatus.CANCELLED
    assert state.partial_output == "first "
    assert state.pending_model_call_id is None

    follow_up = [
        event
        async for event in runtime.follow_up(
            started.run_id,
            "continue after cancel",
            model="test",
            instructions="safe",
        )
    ]
    assert follow_up[0].parent_run_id == started.run_id
    assert reduce_run(follow_up).status == RunStatus.COMPLETED


@pytest.mark.asyncio
async def test_completed_run_rejects_late_cancel(tmp_path: Path) -> None:
    runtime, _ = build_runtime(tmp_path)
    emitted = [event async for event in runtime.start("done", model="test", instructions="safe")]

    with pytest.raises(ValueError, match="cannot be cancelled"):
        await runtime.cancel(emitted[0].run_id)


@pytest.mark.asyncio
async def test_local_cancel_closes_a_stalled_provider_stream(tmp_path: Path) -> None:
    runtime, _ = build_runtime(tmp_path, StalledStreamingProvider())
    stream = runtime.start("stalled", model="test", instructions="safe")
    started = await anext(stream)
    await anext(stream)
    await anext(stream)
    await anext(stream)

    await runtime.cancel(started.run_id)
    remaining = await asyncio.wait_for(_collect(stream), timeout=1)

    assert remaining == []


async def _collect(stream: AsyncIterator[Any]) -> list[Any]:
    return [event async for event in stream]
