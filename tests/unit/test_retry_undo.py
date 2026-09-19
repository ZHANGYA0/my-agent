from __future__ import annotations

from pathlib import Path

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, RunStatus, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_conversation, reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class RecordingProvider:
    name = "retry-undo"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)


def build_runtime(
    tmp_path: Path,
    provider: RecordingProvider,
    store: InMemoryEventStore | None = None,
    *,
    with_echo: bool = False,
) -> tuple[AgentLoop, InMemoryEventStore]:
    event_store = store or InMemoryEventStore()
    registry = ToolRegistry([EchoTool()] if with_echo else [])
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
async def test_retry_creates_child_run_without_source_run_context(tmp_path: Path) -> None:
    provider = RecordingProvider(
        [ModelResponse(final_text="stale"), ModelResponse(final_text="fresh")]
    )
    runtime, store = build_runtime(tmp_path, provider)
    project_workspace = tmp_path / "project-workspace"
    first = [
        event
        async for event in runtime.start(
            "same input",
            model="test",
            instructions="safe",
            workspace=project_workspace,
        )
    ]
    retried = [event async for event in runtime.retry(first[0].run_id)]
    state = reduce_run(retried)

    assert state.status == RunStatus.COMPLETED
    assert state.output == "fresh"
    assert state.retry_of_run_id == first[0].run_id
    assert state.workspace_path == "project-workspace"
    assert retried[0].run_id != first[0].run_id
    assert retried[0].parent_run_id == first[0].run_id
    assert any(event.type == EventType.RUN_RETRY_STARTED for event in retried)
    assert [(item.role, item.content) for item in provider.requests[1].items] == [
        ("user", "same input")
    ]
    assert (await store.load(first[0].run_id)) == first


@pytest.mark.asyncio
async def test_undo_removes_latest_run_only_from_future_context(tmp_path: Path) -> None:
    provider = RecordingProvider(
        [
            ModelResponse(final_text="first answer"),
            ModelResponse(final_text="second answer"),
            ModelResponse(final_text="after undo"),
        ]
    )
    runtime, store = build_runtime(tmp_path, provider)
    first = [
        event
        async for event in runtime.start(
            "first",
            model="test",
            instructions="safe",
            workspace=tmp_path / "project-workspace",
        )
    ]
    second = [
        event
        async for event in runtime.follow_up(
            first[0].run_id,
            "second",
            model="test",
            instructions="safe",
        )
    ]
    second_before_undo = await store.load(second[0].run_id)

    undo_events = [event async for event in runtime.undo(first[0].run_id)]
    projection = reduce_conversation(
        await store.load_conversation(first[0].run_id),
        conversation_id=first[0].run_id,
    )
    assert [event.type for event in undo_events] == [
        EventType.RUN_STARTED,
        EventType.CONVERSATION_UNDO_APPLIED,
        EventType.RUN_COMPLETED,
    ]
    assert reduce_run(undo_events).workspace_path == "project-workspace"
    assert projection.undone_run_ids == [second[0].run_id]
    assert [message.content for message in projection.messages] == [
        "first",
        "first answer",
    ]
    assert (await store.load(second[0].run_id)) == second_before_undo

    followed = [
        event
        async for event in runtime.follow_up(
            first[0].run_id,
            "third",
            model="test",
            instructions="safe",
        )
    ]
    assert reduce_run(followed).output == "after undo"
    assert reduce_run(followed).workspace_path == "project-workspace"
    assert [(item.role, item.content) for item in provider.requests[2].items] == [
        ("user", "first"),
        ("assistant", "first answer"),
        ("user", "third"),
    ]


@pytest.mark.asyncio
async def test_retry_and_undo_reject_runs_that_started_a_tool(tmp_path: Path) -> None:
    provider = RecordingProvider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="echo-1", name="echo", arguments={"text": "x"})]
            ),
            ModelResponse(final_text="done"),
        ]
    )
    runtime, _ = build_runtime(tmp_path, provider, with_echo=True)
    completed = [event async for event in runtime.start("tool", model="test", instructions="safe")]

    with pytest.raises(ValueError, match="cannot retry after a tool execution"):
        _ = [event async for event in runtime.retry(completed[0].run_id)]
    with pytest.raises(ValueError, match="cannot undo after a tool execution"):
        _ = [event async for event in runtime.undo(completed[0].run_id)]


@pytest.mark.asyncio
async def test_retry_rejects_non_latest_and_steered_runs(tmp_path: Path) -> None:
    provider = RecordingProvider(
        [
            ModelResponse(final_text="first"),
            ModelResponse(final_text="second"),
            ModelResponse(final_text="draft"),
            ModelResponse(final_text="revised"),
        ]
    )
    runtime, _ = build_runtime(tmp_path, provider)
    first = [event async for event in runtime.start("first", model="test", instructions="safe")]
    _ = [
        event
        async for event in runtime.follow_up(
            first[0].run_id,
            "second",
            model="test",
            instructions="safe",
        )
    ]
    with pytest.raises(ValueError, match="latest conversation run"):
        _ = [event async for event in runtime.retry(first[0].run_id)]

    stream = runtime.start("steered", model="test", instructions="safe")
    steered_started = await anext(stream)
    while (await anext(stream)).type != EventType.MESSAGE_DELTA:
        pass
    await runtime.steer(steered_started.run_id, "change")
    _ = [event async for event in stream]
    with pytest.raises(ValueError, match="same-input retry"):
        _ = [event async for event in runtime.retry(steered_started.run_id)]
