from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from time import monotonic

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, ModelStreamEvent
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.stream_activity import (
    current_stream_activity,
    record_adapter_frame,
    record_response_frame,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class PausingProvider:
    name = "pausing"

    def __init__(self, *, first: bool = True, interval: float | None = None) -> None:
        self.first = first
        self.interval = interval
        self.calls = 0
        self.closed = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        raise AssertionError("Must use stream")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.calls += 1
        try:
            if self.first:
                yield ModelStreamEvent.text_delta("prefix")
            if self.interval is None:
                await asyncio.Event().wait()
            else:
                while True:
                    await asyncio.sleep(self.interval)
                    yield ModelStreamEvent.reasoning_delta("progress")
        finally:
            self.closed += 1


async def next_in_new_task(stream: AsyncIterator[ModelStreamEvent]) -> ModelStreamEvent:
    # AgentLoop deliberately uses a separate task for every cancellation-safe read.
    return await asyncio.create_task(anext(stream))


@pytest.mark.asyncio
async def test_stream_timeout_survives_task_switch_after_first_delta() -> None:
    provider = PausingProvider()
    gateway = ModelGateway(provider, ModelGatewayOptions(timeout_seconds=0.03))
    stream = gateway.stream(ModelRequest(model="test", instructions="test", items=[]))
    assert (await next_in_new_task(stream)).delta == "prefix"

    async def observe() -> None:
        with pytest.raises(ModelProviderError) as captured:
            await next_in_new_task(stream)
        assert captured.value.kind == ProviderErrorKind.TIMEOUT
        assert captured.value.attempts == 1
        diagnostics = captured.value.attempt_diagnostics
        assert len(diagnostics) == 1
        assert diagnostics[0]["outcome"] == "timeout"
        assert diagnostics[0]["delivered_event_counts"] == {"text_delta": 1}

    # This outer cap is only a test watchdog, not the production timeout under test.
    started = monotonic()
    await asyncio.wait_for(observe(), timeout=0.5)
    assert monotonic() - started < 0.3, "Only the test watchdog stopped the stalled stream"
    assert provider.calls == provider.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["text", "reasoning", "tool"])
async def test_stream_active_progress_can_exceed_old_total_deadline(kind: str) -> None:
    class ActiveProvider(PausingProvider):
        async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
            self.calls += 1
            try:
                for _ in range(16):
                    await asyncio.sleep(0.01)
                    if kind == "tool":
                        # Adapter sees parameters before producing a normalized event.
                        record_response_frame("response.function_call_arguments.delta", "{")
                    elif kind == "reasoning":
                        yield ModelStreamEvent.reasoning_delta("progress")
                    else:
                        yield ModelStreamEvent.text_delta("progress")
                yield ModelStreamEvent.completed(ModelResponse(final_text="done"))
            finally:
                self.closed += 1

    provider = ActiveProvider()
    gateway = ModelGateway(provider, ModelGatewayOptions(timeout_seconds=0.08))
    stream = gateway.stream(ModelRequest(model="test", instructions="test", items=[]))
    started = monotonic()
    async with asyncio.timeout(2):
        while True:
            event = await next_in_new_task(stream)
            assert current_stream_activity.get() is None
            if event.type == "completed":
                assert event.response is not None
                assert event.response.final_text == "done"
                assert (
                    event.response.provider_metadata["gateway_attempts"][0]["timeout_mode"]
                    == "stream_idle"
                )
                break
    await stream.aclose()
    assert monotonic() - started > 0.08
    assert provider.calls == provider.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["heartbeat", "empty_adapter_text", "empty_domain_text"])
async def test_heartbeats_and_empty_deltas_do_not_extend_idle_timeout(kind: str) -> None:
    class HeartbeatProvider(PausingProvider):
        async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
            self.calls += 1
            try:
                for _ in range(100):
                    await asyncio.sleep(0.005)
                    if kind == "heartbeat":
                        record_response_frame("response.in_progress", None)
                    elif kind == "empty_adapter_text":
                        record_response_frame("response.output_text.delta", "")
                    else:
                        yield ModelStreamEvent.text_delta("")
                yield ModelStreamEvent.completed(ModelResponse(final_text="too late"))
            finally:
                self.closed += 1

    provider = HeartbeatProvider()
    gateway = ModelGateway(provider, ModelGatewayOptions(timeout_seconds=0.04, max_attempts=1))
    stream = gateway.stream(ModelRequest(model="test", instructions="test", items=[]))
    async with asyncio.timeout(1):
        with pytest.raises(ModelProviderError, match="idle timeout exceeded") as captured:
            await next_in_new_task(stream)
    assert captured.value.kind == ProviderErrorKind.TIMEOUT
    assert captured.value.attempt_diagnostics[0]["timeout_mode"] == "stream_idle"
    assert provider.calls == provider.closed == 1
    assert current_stream_activity.get() is None


@pytest.mark.asyncio
async def test_consumer_processing_time_is_not_provider_idle_time() -> None:
    provider = PausingProvider(interval=0.005)
    stream = ModelGateway(provider, ModelGatewayOptions(timeout_seconds=0.03)).stream(
        ModelRequest(model="test", instructions="test", items=[])
    )
    assert (await next_in_new_task(stream)).delta == "prefix"
    await asyncio.sleep(0.06)
    assert (await next_in_new_task(stream)).delta == "progress"
    await stream.aclose()
    assert provider.closed == 1


@pytest.mark.asyncio
async def test_overall_task_deadline_still_cancels_an_active_stream() -> None:
    provider = PausingProvider(interval=0.005)
    stream = ModelGateway(provider, ModelGatewayOptions(timeout_seconds=0.5)).stream(
        ModelRequest(model="test", instructions="test", items=[])
    )
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.06):
            while True:
                await next_in_new_task(stream)
    await stream.aclose()
    assert provider.closed == provider.calls == 1
    assert current_stream_activity.get() is None


@pytest.mark.asyncio
async def test_stream_timeout_retries_only_before_delivery() -> None:
    provider = PausingProvider(first=False)
    gateway = ModelGateway(
        provider,
        ModelGatewayOptions(max_attempts=2, timeout_seconds=0.02, initial_backoff_seconds=0),
    )
    stream = gateway.stream(ModelRequest(model="test", instructions="test", items=[]))
    with pytest.raises(ModelProviderError) as captured:
        await next_in_new_task(stream)
    assert captured.value.kind == ProviderErrorKind.TIMEOUT
    assert captured.value.attempts == 2
    assert provider.calls == provider.closed == 2


@pytest.mark.asyncio
async def test_reader_cancellation_stays_cancellation_and_closes_provider() -> None:
    provider = PausingProvider()
    stream = ModelGateway(provider).stream(
        ModelRequest(model="test", instructions="test", items=[])
    )
    await next_in_new_task(stream)
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert provider.closed == provider.calls == 1
    assert current_stream_activity.get() is None


def runtime_for(tmp_path: Path, gateway: ModelGateway) -> AgentLoop:
    registry = ToolRegistry()
    return AgentLoop(
        provider=gateway,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
    )


@pytest.mark.asyncio
async def test_runtime_persists_attempt_diagnostics_for_final_failure(tmp_path: Path) -> None:
    provider = PausingProvider(first=False)
    runtime = runtime_for(
        tmp_path,
        ModelGateway(
            provider,
            ModelGatewayOptions(timeout_seconds=0.01, max_attempts=2, initial_backoff_seconds=0),
        ),
    )
    events = [event async for event in runtime.start("test", model="test", instructions="test")]
    failures = [event for event in events if event.type == EventType.MODEL_FAILED]
    assert failures
    for failure in failures:
        diagnostics = failure.payload["attempt_diagnostics"]
        assert [item["attempt"] for item in diagnostics] == [1, 2]
        assert [item["outcome"] for item in diagnostics] == ["timeout", "timeout"]


@pytest.mark.asyncio
async def test_success_diagnostics_are_logged_but_not_replayed_as_model_context(
    tmp_path: Path,
) -> None:
    class CapturingProvider(PausingProvider):
        def __init__(self) -> None:
            super().__init__()
            self.requests: list[ModelRequest] = []

        async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
            self.requests.append(request)
            yield ModelStreamEvent.text_delta("answer")
            yield ModelStreamEvent.completed(ModelResponse(final_text="answer"))

    provider = CapturingProvider()
    runtime = runtime_for(tmp_path, ModelGateway(provider))
    events = [event async for event in runtime.start("first", model="test", instructions="test")]
    completed = next(event for event in events if event.type == EventType.MODEL_COMPLETED)
    assert completed.payload["provider_metadata"]["gateway_attempts"][0]["outcome"] == "completed"
    follow_up = [
        event
        async for event in runtime.follow_up(
            events[0].run_id, "second", model="test", instructions="test"
        )
    ]
    assert follow_up
    assert len(provider.requests) == 2
    assert "gateway_attempts" not in provider.requests[1].model_dump_json()


@pytest.mark.asyncio
async def test_stream_activity_is_scoped_to_each_read_and_concurrent_attempt() -> None:
    class ObservedProvider(PausingProvider):
        async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
            record_adapter_frame("reasoning")
            await asyncio.sleep(0)
            record_adapter_frame("text")
            yield ModelStreamEvent.text_delta("not telemetry")
            record_adapter_frame("other")
            yield ModelStreamEvent.completed(ModelResponse(final_text=request.model))

    async def collect(model: str) -> ModelResponse:
        stream = ModelGateway(ObservedProvider()).stream(
            ModelRequest(model=model, instructions="test", items=[])
        )
        first = await next_in_new_task(stream)
        assert first.delta == "not telemetry"
        assert current_stream_activity.get() is None
        final = await next_in_new_task(stream)
        await stream.aclose()
        assert final.response is not None
        return final.response

    left, right = await asyncio.gather(collect("left"), collect("right"))
    for response in (left, right):
        metadata = response.provider_metadata["gateway_attempts"]
        assert len(metadata) == 1
        assert metadata[0]["adapter_frame_counts"] == {"reasoning": 1, "text": 1, "other": 1}
        assert "not telemetry" not in str(metadata)
    assert left.final_text == "left"
    assert right.final_text == "right"
    assert current_stream_activity.get() is None
