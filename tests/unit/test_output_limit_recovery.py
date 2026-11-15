from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from openai import AsyncOpenAI

from my_agent.context.budget import ContextBudget
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    RunBudget,
    RunStatus,
    TokenUsage,
    ToolCall,
)
from my_agent.models.gateway import ModelGateway
from my_agent.models.providers.compatible import OpenAICompatibleChatProvider
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.invariants import validate_run_events
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_conversation, reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class Provider:
    name = "output-recovery"
    capabilities = ModelProviderCapabilities(reasoning_effort=True, tool_calling=True)

    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)


def runtime(tmp_path: Path, provider: Any, store: InMemoryEventStore) -> AgentLoop:
    registry = ToolRegistry([EchoTool()])
    return AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(max_output_tokens=4096),
        event_store=store,
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        options=RunOptions(
            workspace=tmp_path,
            context_management_v2=True,
            model_context_window_tokens=16_384,
            max_output_tokens_per_call=512,
        ),
    )


def limited(text: str = "", **kwargs: Any) -> ModelResponse:
    return ModelResponse(
        stop_reason="output_limit",
        final_text=text or None,
        usage=TokenUsage(input_tokens=10, output_tokens=128, total_tokens=138),
        **kwargs,
    )


@pytest.mark.asyncio
async def test_keeps_continuing_past_fixed_retry_counts_and_combines_answer(tmp_path: Path) -> None:
    provider = Provider(
        [*[limited(f"part-{i}\n") for i in range(6)], ModelResponse(final_text="finished")]
    )
    store = InMemoryEventStore()
    loop = runtime(tmp_path, provider, store)
    events = [
        event
        async for event in loop.start(
            "Complete the task",
            model="test",
            instructions="test",
            budget=RunBudget(max_turns=1, max_output_tokens_per_call=128),
        )
    ]
    state = reduce_run(events)
    assert state.status == RunStatus.COMPLETED
    assert state.output == "".join(f"part-{i}\n" for i in range(6)) + "finished"
    assert len(provider.requests) == 7
    assert state.usage.total_tokens == 6 * 138
    assert not any(event.type in {EventType.MODEL_FAILED, EventType.RUN_FAILED} for event in events)
    assert sum(event.payload.get("warning") is True for event in events) == 1
    assert not any(item.output_continuation for item in state.items)
    assert [message.content for message in reduce_conversation(events).messages] == [
        "Complete the task",
        state.output,
    ]
    assert validate_run_events(events) == events
    for request in provider.requests[1:]:
        assert request.max_output_tokens == 128
        assert sum(item.role == "user" for item in request.items) == 2
        assert "exact stopping point" in (request.items[-1].content or "")
    expected = ContextBudget(context_window_tokens=16_384, max_output_tokens=128).input_budget
    assert {
        event.payload["threshold_tokens"]
        for event in events
        if event.type == EventType.CONTEXT_WINDOW_SELECTED
    } == {expected}


@pytest.mark.asyncio
async def test_truncated_calls_are_not_executed_and_completed_tools_not_replayed(
    tmp_path: Path,
) -> None:
    provider = Provider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="done", name="echo", arguments={"text": "ok"})]
            ),
            limited(
                tool_calls=[ToolCall(call_id="broken", name="echo", arguments={})],
                provider_metadata={"truncated_tool_calls": True},
            ),
            ModelResponse(
                tool_calls=[ToolCall(call_id="new", name="echo", arguments={"text": "new"})]
            ),
            ModelResponse(final_text="finished"),
        ]
    )
    events = [
        event
        async for event in runtime(tmp_path, provider, InMemoryEventStore()).start(
            "Use tools",
            model="test",
            instructions="test",
            budget=RunBudget(max_output_tokens_per_call=128),
        )
    ]
    assert [
        event.payload["call"]["call_id"] for event in events if event.type == EventType.TOOL_STARTED
    ] == ["done", "new"]
    assert "NOT executed" in (provider.requests[2].items[-1].content or "")
    assert (
        sum(
            item.call_id == "done" and item.kind == "tool_result"
            for item in provider.requests[2].items
        )
        == 1
    )
    assert reduce_run(events).status == RunStatus.COMPLETED
    validate_run_events(events)


@pytest.mark.asyncio
async def test_resume_after_durable_partial_and_cancel_between_continuations(
    tmp_path: Path,
) -> None:
    store = InMemoryEventStore()
    first = Provider([limited("first ")])
    stream = runtime(tmp_path, first, store).start("task", model="test", instructions="test")
    async for event in stream:
        if event.type == EventType.MODEL_COMPLETED:
            run_id = event.run_id
            break
    await stream.aclose()
    second = Provider([ModelResponse(final_text="last")])
    recovered = [event async for event in runtime(tmp_path, second, store).recover(run_id)]
    state = reduce_run(await store.load(run_id))
    assert state.output == "first last"
    assert recovered[-1].type == EventType.RUN_COMPLETED
    assert second.requests[0].items[-2].content == "first "

    third = Provider([limited("cancel me")])
    loop = runtime(tmp_path, third, store)
    stream = loop.start("task", model="test", instructions="test")
    async for event in stream:
        if event.type == EventType.MODEL_COMPLETED:
            await loop.cancel(event.run_id)
    assert len(third.requests) == 1
    assert reduce_run(await store.load(event.run_id)).status == RunStatus.CANCELLED


@pytest.mark.asyncio
async def test_reasoning_only_limit_adjusts_reasoning_and_preserves_total_budget(
    tmp_path: Path,
) -> None:
    provider = Provider(
        [
            limited(reasoning="unfinished analysis"),
            ModelResponse(final_text="answer"),
        ]
    )
    events = [
        event
        async for event in runtime(tmp_path, provider, InMemoryEventStore()).start(
            "task",
            model="test",
            instructions="test",
            budget=RunBudget(max_output_tokens_per_call=128, reasoning_effort="high"),
        )
    ]
    assert provider.requests[1].reasoning_effort == "none"
    assert "FROM THE BEGINNING" in (provider.requests[1].items[-1].content or "")
    assert "unfinished analysis" in (provider.requests[1].items[-1].content or "")
    assert reduce_run(events).status == RunStatus.COMPLETED
    provider = Provider(
        [
            limited("partial").model_copy(
                update={
                    "usage": TokenUsage(input_tokens=872, output_tokens=128, total_tokens=1000),
                }
            )
        ]
    )
    events = [
        event
        async for event in runtime(tmp_path, provider, InMemoryEventStore()).start(
            "task",
            model="test",
            instructions="test",
            budget=RunBudget(max_output_tokens_per_call=128, max_total_tokens=1000),
        )
    ]
    assert events[-1].type == EventType.RUN_BUDGET_EXHAUSTED
    assert events[-1].payload["dimension"] == "total_tokens"
    assert len(provider.requests) == 1


@pytest.mark.asyncio
async def test_actual_responses_sse_sdk_gateway_runtime_recover_length_stop(tmp_path: Path) -> None:
    requests: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        partial = len(requests) == 1
        text = "first " if partial else "last"
        response = {
            "id": f"resp-{len(requests)}",
            "object": "response",
            "created_at": 1,
            "model": "test",
            "status": "incomplete" if partial else "completed",
            "incomplete_details": {"reason": "max_output_tokens"} if partial else None,
            "output": [
                {
                    "id": "msg",
                    "type": "message",
                    "role": "assistant",
                    "status": "incomplete" if partial else "completed",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                }
            ],
            "usage": {"input_tokens": 10, "output_tokens": 128, "total_tokens": 138},
        }
        payloads = [
            {
                "type": "response.created",
                "response": {**response, "output": [], "status": "in_progress"},
                "sequence_number": 0,
            },
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {**response["output"][0], "content": [], "status": "in_progress"},
                "sequence_number": 1,
            },
            {
                "type": "response.content_part.added",
                "item_id": "msg",
                "output_index": 0,
                "content_index": 0,
                "part": {"type": "output_text", "text": "", "annotations": []},
                "sequence_number": 2,
            },
            {
                "type": "response.output_text.delta",
                "delta": text,
                "item_id": "msg",
                "output_index": 0,
                "content_index": 0,
                "sequence_number": 3,
            },
            {
                "type": "response.incomplete" if partial else "response.completed",
                "response": response,
                "sequence_number": 4,
            },
        ]
        sse = "".join(f"data: {json.dumps(payload)}\n\n" for payload in payloads)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http_client:
        client = AsyncOpenAI(
            api_key="local-test",
            base_url="http://test/v1",
            http_client=http_client,
        )
        provider = ModelGateway(OpenAIResponsesProvider(client))
        stream: AsyncIterator[Any] = runtime(tmp_path, provider, InMemoryEventStore()).start(
            "task",
            model="test",
            instructions="test",
            budget=RunBudget(max_turns=1, max_output_tokens_per_call=128),
        )
        events = [event async for event in stream]
    assert reduce_run(events).output == "first last"
    assert len(requests) == 2
    assert all(request["max_output_tokens"] == 128 for request in requests)
    assert requests[1]["input"][-2]["content"] == "first "
    assert reduce_run(events).usage.output_tokens == 256
    validate_run_events(events)


@pytest.mark.asyncio
async def test_long_continuation_fits_context_without_losing_delivered_text(tmp_path: Path) -> None:
    first, second = "first text " * 1800, "second text " * 1800
    provider = Provider([limited(first), limited(second), ModelResponse(final_text="finished")])
    loop = runtime(tmp_path, provider, InMemoryEventStore())
    loop._options = RunOptions(
        workspace=tmp_path,
        context_management_v2=True,
        model_context_window_tokens=4096,
    )
    events = [
        event
        async for event in loop.start(
            "Keep the entire answer",
            model="test",
            instructions="test",
            budget=RunBudget(max_turns=1, max_output_tokens_per_call=128),
        )
    ]
    assert reduce_run(events).output == first + second + "finished"
    assert "Earlier answer text has already been delivered" in (
        provider.requests[-1].items[-2].content or ""
    )
    capacity = ContextBudget(context_window_tokens=4096, max_output_tokens=128)
    assert all(
        HeuristicTokenEstimator().estimate_request(request) <= capacity.input_budget
        for request in provider.requests
    )


@pytest.mark.asyncio
async def test_terminal_json_can_continue_inside_json_string(tmp_path: Path) -> None:
    provider = Provider(
        [
            *[
                ModelResponse(
                    tool_calls=[
                        ToolCall(call_id=f"echo-{i}", name="echo", arguments={"text": str(i)}),
                    ]
                )
                for i in range(3)
            ],
            limited('{"final_answer": "first '),
            ModelResponse(final_text='last"}'),
        ]
    )
    loop = runtime(tmp_path, provider, InMemoryEventStore())
    loop._options = RunOptions(
        workspace=tmp_path,
        terminal_synthesis_enabled=True,
        terminal_json_output=True,
        context_management_v2=True,
    )
    events = [
        event
        async for event in loop.start(
            "task",
            model="test",
            instructions="test",
            budget=RunBudget(
                max_turns=4, max_output_tokens_per_call=128, terminal_synthesis_enabled=True
            ),
        )
    ]
    assert reduce_run(events).output == "first last"
    assert provider.requests[-1].tool_choice == "none"


@pytest.mark.asyncio
async def test_chat_completion_length_preserves_text_usage_and_rejects_partial_arguments() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "partial-chat",
                "object": "chat.completion",
                "created": 1,
                "model": "test",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "length",
                        "message": {
                            "role": "assistant",
                            "content": "partial text",
                            "tool_calls": [
                                {
                                    "id": "broken",
                                    "type": "function",
                                    "function": {
                                        "name": "echo",
                                        "arguments": '{"text":',
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 128, "total_tokens": 138},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http_client:
        client = AsyncOpenAI(
            api_key="local-test",
            base_url="http://test/v1",
            http_client=http_client,
        )
        provider = OpenAICompatibleChatProvider(base_url="http://test/v1", client=client)
        response = await provider.generate(ModelRequest(model="test", instructions="", items=[]))
    assert response.stop_reason == "output_limit"
    assert response.final_text == "partial text"
    assert response.tool_calls == []
    assert response.provider_metadata["truncated_tool_calls"] is True
    assert response.usage.total_tokens == 138


@pytest.mark.asyncio
async def test_length_during_auxiliary_terminal_recovery_keeps_continuing(tmp_path: Path) -> None:
    provider = Provider(
        [
            *[
                ModelResponse(
                    tool_calls=[
                        ToolCall(call_id=f"echo-{i}", name="echo", arguments={"text": str(i)}),
                    ]
                )
                for i in range(3)
            ],
            ModelResponse(),  # triggers the existing terminal JSON recovery call
            limited('{"final_answer": "first '),
            ModelResponse(final_text='last"}'),
        ]
    )
    loop = runtime(tmp_path, provider, InMemoryEventStore())
    loop._options = RunOptions(
        workspace=tmp_path,
        terminal_synthesis_enabled=True,
        terminal_json_output=True,
        context_management_v2=True,
    )
    events = [
        event
        async for event in loop.start(
            "task",
            model="test",
            instructions="test",
            budget=RunBudget(
                max_turns=4, max_output_tokens_per_call=128, terminal_synthesis_enabled=True
            ),
        )
    ]
    assert reduce_run(events).output == "first last"
    assert reduce_run(events).status == RunStatus.COMPLETED
    validate_run_events(events)
