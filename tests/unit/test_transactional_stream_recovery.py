"""Opt-in recovery: no partial turn is ever committed or executed."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from openai import AsyncOpenAI

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelRequest,
    ModelResponse,
    ModelStreamEvent,
    RunBudget,
    RunStatus,
    ToolCall,
)
from my_agent.models.errors import ModelProviderError
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.providers.deepseek import DeepSeekResponsesProvider
from my_agent.models.stream_activity import record_response_frame
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry

REQUEST = ModelRequest(model="deepseek-v4.1-flash", instructions="synthetic test", items=[])


class FaultProvider:
    name = "fault"

    def __init__(self, mode: str = "recover") -> None:
        self.mode = mode
        self.calls = self.closed = 0
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        raise AssertionError("stream only")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.calls += 1
        self.requests.append(request)
        try:
            if self.calls == 1 or self.mode in {"fail", "stall", "eof", "progress"}:
                yield ModelStreamEvent.reasoning_delta("discard reasoning")
                yield ModelStreamEvent.text_delta("discard text")
                record_response_frame("response.function_call_arguments.delta", '{"text":')
                if self.mode == "progress":
                    while True:
                        await asyncio.sleep(0.01)
                        record_response_frame("response.function_call_arguments.delta", "x")
                if self.mode == "stall":
                    await asyncio.Event().wait()
                if self.mode == "eof":
                    return
                raise httpx.ReadError("synthetic wire drop")
            if self.mode == "tool" and self.calls == 2:
                yield ModelStreamEvent.completed(
                    ModelResponse(
                        tool_calls=[
                            ToolCall(call_id="safe-call", name="echo", arguments={"text": "safe"}),
                        ]
                    )
                )
            else:
                yield ModelStreamEvent.text_delta("complete")
                yield ModelStreamEvent.completed(ModelResponse(final_text="complete"))
        finally:
            self.closed += 1


def gateway(provider: Any, **kwargs: Any) -> ModelGateway:
    return ModelGateway(
        provider,
        ModelGatewayOptions(
            max_attempts=2,
            transactional_stream=True,
            initial_backoff_seconds=0,
            timeout_seconds=0.2,
            **kwargs,
        ),
    )


def runtime(tmp_path: Path, provider: Any, tool: Any = None) -> tuple[AgentLoop, Any]:
    store = InMemoryEventStore()
    registry = ToolRegistry([tool] if tool else [])
    return AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
    ), store


@pytest.mark.asyncio
async def test_recovers_and_discards_partial_text_reasoning_and_usage() -> None:
    provider = FaultProvider()
    events = [event async for event in gateway(provider).stream(REQUEST)]
    assert provider.calls == provider.closed == 2
    assert [event.delta for event in events if event.delta] == ["complete"]
    response = events[-1].response
    assert response is not None
    metadata = response.provider_metadata
    assert metadata["stream_recovery"]["incomplete_attempt_usage_unknown"] is True
    assert metadata["gateway_attempts"][0]["discarded"] is True
    assert metadata["gateway_attempts"][0]["delivered_event_counts"] == {}
    assert "discard text" not in str(metadata)


@pytest.mark.asyncio
async def test_runtime_commits_one_tool_once_and_keeps_history_clean(tmp_path: Path) -> None:
    class Counter(EchoTool):
        calls = 0

        async def execute(self, arguments: Any, context: Any) -> str:
            self.calls += 1
            return await super().execute(arguments, context)

    provider = FaultProvider("tool")
    tool = Counter()
    loop, store = runtime(tmp_path, gateway(provider), tool)
    events = [event async for event in loop.start("synthetic", model="test", instructions="test")]
    state = reduce_run(await store.load(events[0].run_id))
    assert state.status == RunStatus.COMPLETED
    assert tool.calls == 1
    assert provider.calls == 3  # failed stream, completed tool, next completed answer
    assert state.output == "complete"
    assert "discard" not in str(state.items)
    assert all("discard" not in str(request.items) for request in provider.requests)


@pytest.mark.asyncio
async def test_runtime_does_not_multiply_gateway_attempt_cap(tmp_path: Path) -> None:
    provider = FaultProvider("fail")
    loop, _ = runtime(tmp_path, gateway(provider))
    events = [event async for event in loop.start("synthetic", model="test", instructions="test")]
    assert provider.calls == provider.closed == 2
    failed = [event for event in events if event.type == EventType.MODEL_FAILED]
    assert len(failed) == 1
    assert failed[0].payload["stream_recovery_exhausted"] is True
    assert failed[0].payload["attempts"] == 2
    assert not any(event.type == EventType.MESSAGE_DELTA for event in events)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["fail", "eof"])
async def test_repeated_failure_or_empty_eof_is_bounded(mode: str) -> None:
    provider = FaultProvider(mode)
    emitted = []
    with pytest.raises(ModelProviderError) as captured:
        async for event in gateway(provider).stream(REQUEST):
            emitted.append(event)
    assert not emitted
    assert provider.calls == provider.closed == captured.value.attempts == 2
    assert captured.value.stream_recovery_exhausted


@pytest.mark.asyncio
async def test_buffer_limit_is_nonretryable_and_bounded() -> None:
    provider = FaultProvider()
    with pytest.raises(ModelProviderError, match="buffer limit") as captured:
        _ = [event async for event in gateway(provider, max_stream_buffer_bytes=10).stream(REQUEST)]
    assert not captured.value.retryable
    assert provider.calls == provider.closed == 1


@pytest.mark.asyncio
async def test_cancel_closes_without_retry_or_commit() -> None:
    provider = FaultProvider("stall")
    stream = gateway(provider).stream(REQUEST)
    read = asyncio.create_task(anext(stream))
    await asyncio.sleep(0.01)
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read
    await stream.aclose()
    assert provider.calls == provider.closed == 1


@pytest.mark.asyncio
async def test_original_total_runtime_deadline_still_interrupts_progress(tmp_path: Path) -> None:
    provider = FaultProvider("progress")
    loop, _ = runtime(tmp_path, gateway(provider))
    async with asyncio.timeout(2):
        events = [
            event
            async for event in loop.start(
                "synthetic",
                model="test",
                instructions="test",
                budget=RunBudget(max_wall_time_seconds=0.07),
            )
        ]
    assert provider.calls == provider.closed == 1
    assert events[-1].payload["dimension"] == "wall_time_seconds"
    assert not any(event.type == EventType.MESSAGE_DELTA for event in events)


def sse_bytes(text: str = "complete", *, complete: bool = True) -> bytes:
    """Synthetic protocol, never old benchmark prompts or outputs."""
    response = {
        "id": "r-test",
        "object": "response",
        "created_at": 1,
        "status": "in_progress",
        "model": "test",
        "output": [],
        "parallel_tool_calls": True,
        "tools": [],
        "tool_choice": "auto",
    }
    message = {
        "id": "m-test",
        "type": "message",
        "role": "assistant",
        "status": "in_progress",
        "content": [],
    }
    part = {"type": "output_text", "text": "", "annotations": [], "logprobs": []}
    frames = [
        {"type": "response.created", "response": response},
        {"type": "response.output_item.added", "output_index": 0, "item": message},
        {
            "type": "response.content_part.added",
            "output_index": 0,
            "item_id": "m-test",
            "content_index": 0,
            "part": part,
        },
        {
            "type": "response.output_text.delta",
            "output_index": 0,
            "item_id": "m-test",
            "content_index": 0,
            "delta": text,
            "logprobs": [],
        },
    ]
    if complete:
        final_message = {**message, "status": "completed", "content": [{**part, "text": text}]}
        frames.extend(
            [
                {"type": "response.output_item.done", "output_index": 0, "item": final_message},
                {
                    "type": "response.completed",
                    "response": {
                        **response,
                        "status": "completed",
                        "output": [final_message],
                        "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3},
                    },
                },
            ]
        )
    return b"".join(
        ("data: " + json.dumps({**frame, "sequence_number": index}) + "\n\n").encode()
        for index, frame in enumerate(frames)
    )


class WireStream(httpx.AsyncByteStream):
    def __init__(self, *, fail: bool) -> None:
        self.fail = fail
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield sse_bytes("discard" if self.fail else "complete", complete=not self.fail)
        if self.fail:
            raise httpx.ReadError("synthetic partial HTTP200 ReadError")

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize("transactional", [False, True])
async def test_real_installed_sdk_fault_injection_before_after(transactional: bool) -> None:
    streams: list[WireStream] = []

    async def serve(request: httpx.Request) -> httpx.Response:
        stream = WireStream(fail=not streams)
        streams.append(stream)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async with AsyncOpenAI(
        api_key="synthetic",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(serve)),
    ) as sdk:
        provider = DeepSeekResponsesProvider("synthetic", client=sdk)
        model = ModelGateway(
            provider,
            ModelGatewayOptions(
                max_attempts=2,
                transactional_stream=transactional,
                initial_backoff_seconds=0,
            ),
        )
        events = []
        try:
            async for event in model.stream(REQUEST):
                events.append(event)
        except ModelProviderError:
            assert not transactional
        else:
            assert transactional
        assert [event.delta for event in events if event.delta] == [
            "complete" if transactional else "discard",
        ]
        assert len(streams) == (2 if transactional else 1)
        assert all(stream.closed for stream in streams)


@pytest.mark.asyncio
async def test_composition_only_disables_nested_sdk_retries_when_opted_in() -> None:
    default = build_provider(Settings(provider="deepseek", deepseek_api_key="synthetic"))
    candidate = build_provider(
        Settings(provider="deepseek", deepseek_api_key="synthetic", model_stream_transactional=True)
    )
    try:
        assert default._client.max_retries == 2
        assert candidate._client.max_retries == 0
    finally:
        await default._client.close()
        await candidate._client.close()
