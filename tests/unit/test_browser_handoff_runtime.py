from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelRequest,
    ModelResponse,
    RiskLevel,
    RunStatus,
    ToolCall,
    ToolSpec,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.invariants import EventStreamInvariantError, validate_run_events
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.storage.protocol import ConcurrencyError
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import ResultView
from my_agent.tools.results import LocalToolResultStore


class Provider:
    name = "scripted"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            return ModelResponse(
                tool_calls=[ToolCall(call_id="handoff", name="test_handoff", arguments={})]
            )
        return ModelResponse(final_text="done")


class Handoff:
    def __init__(self) -> None:
        self.calls = 0
        self.reads = 0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="test_handoff",
            description="Fixture",
            input_schema={"type": "object"},
            risk_level=RiskLevel.R0_READ_ONLY,
            has_side_effects=True,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        self.calls += 1
        return {"page_id": "test-page", "status": "waiting_for_user"}

    def human_input_request(self, result: Any) -> dict[str, Any]:
        return {"page_id": result["page_id"]}

    async def resume_human(
        self, request: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        self.reads += 1
        return {"html": "fresh external content", "page_id": request["page_id"]}


def fixture_runtime(tmp_path: Path) -> tuple[AgentLoop, InMemoryEventStore, Provider, Handoff]:
    provider, tool, store = Provider(), Handoff(), InMemoryEventStore()
    registry = ToolRegistry([tool])
    runtime = AgentLoop(
        provider=provider,
        registry=registry,
        executor=DefaultToolExecutor(registry),
        context_builder=DefaultContextBuilder(),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_turns=5),
    )
    return runtime, store, provider, tool


@pytest.mark.asyncio
async def test_handoff_pauses_without_approval_and_rereads_without_replay(tmp_path: Path) -> None:
    runtime, store, provider, tool = fixture_runtime(tmp_path)
    events = [event async for event in runtime.start("test", model="test", instructions="test")]
    state = reduce_run(events)
    assert state.status == RunStatus.WAITING_USER
    assert state.pending_approval_id is None
    assert len(provider.requests) == 1 and tool.calls == 1 and tool.reads == 0
    assert not any(event.type == EventType.RUN_PAUSED for event in events)
    with pytest.raises(ValueError, match="not recoverable"):
        _ = [event async for event in runtime.recover(state.run_id)]
    _ = [event async for event in runtime.continue_human(state.run_id)]
    final = reduce_run(await store.load(state.run_id))
    assert final.status == RunStatus.COMPLETED
    assert tool.calls == 1 and tool.reads == 1 and len(provider.requests) == 2
    assert final.turns == 2  # waiting does not consume additional model turns
    assert "fresh external content" in str(provider.requests[1].items)
    assert any(item.context_trust == "untrusted_external" for item in final.items)
    with pytest.raises(ValueError, match="not waiting"):
        _ = [event async for event in runtime.continue_human(state.run_id)]


@pytest.mark.asyncio
async def test_handoff_cancel_never_calls_model_again(tmp_path: Path) -> None:
    runtime, store, provider, tool = fixture_runtime(tmp_path)
    events = [event async for event in runtime.start("test", model="test", instructions="test")]
    await runtime.cancel(events[0].run_id)
    state = reduce_run(await store.load(events[0].run_id))
    assert state.status == RunStatus.CANCELLED and state.pending_human_input is None
    assert len(provider.requests) == 1 and tool.reads == 0


@pytest.mark.asyncio
async def test_handoff_does_not_extend_hard_deadline(tmp_path: Path) -> None:
    runtime, store, provider, tool = fixture_runtime(tmp_path)
    events = [event async for event in runtime.start("test", model="test", instructions="test")]
    runtime._now = lambda: datetime.now(UTC) + timedelta(days=10)  # pyright: ignore[reportPrivateUsage]
    _ = [event async for event in runtime.continue_human(events[0].run_id)]
    state = reduce_run(await store.load(events[0].run_id))
    assert state.status == RunStatus.FAILED
    assert len(provider.requests) == 1 and tool.reads == 0


@pytest.mark.asyncio
async def test_handoff_invariants_reject_automatic_execution_and_unmatched_resume(
    tmp_path: Path,
) -> None:
    runtime, _, _, _ = fixture_runtime(tmp_path)
    events = [event async for event in runtime.start("test", model="test", instructions="test")]
    last = events[-1]
    illegal = last.model_copy(
        update={
            "type": EventType.TURN_STARTED,
            "sequence": last.sequence + 1,
            "parent_event_id": last.id,
        }
    )
    from uuid import uuid4

    illegal = illegal.model_copy(update={"id": uuid4()})
    with pytest.raises(EventStreamInvariantError, match="Waiting for human"):
        validate_run_events([*events, illegal])
    illegal = illegal.model_copy(
        update={"type": EventType.HUMAN_INPUT_RESUMED, "payload": {"request_event_id": "wrong"}}
    )
    with pytest.raises(EventStreamInvariantError, match="match its pending"):
        validate_run_events([*events, illegal])


@pytest.mark.asyncio
async def test_concurrent_continuations_cannot_commit_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, store, provider, tool = fixture_runtime(tmp_path)
    events = [event async for event in runtime.start("test", model="test", instructions="test")]
    barrier = asyncio.Event()

    async def reread(request: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        tool.reads += 1
        if tool.reads == 2:
            barrier.set()
        await barrier.wait()
        return {"html": "fresh", "page_id": request["page_id"]}

    monkeypatch.setattr(tool, "resume_human", reread)

    async def proceed() -> list[Any]:
        return [event async for event in runtime.continue_human(events[0].run_id)]

    outcomes = await asyncio.gather(proceed(), proceed(), return_exceptions=True)
    assert sum(isinstance(item, ConcurrencyError) for item in outcomes) == 1
    final_events = await store.load(events[0].run_id)
    assert sum(event.type == EventType.HUMAN_INPUT_RESUMED for event in final_events) == 1
    assert reduce_run(final_events).status == RunStatus.COMPLETED
    assert len(provider.requests) == 2 and tool.calls == 1


@pytest.mark.asyncio
async def test_fresh_handoff_snapshot_is_fully_pageable_and_searchable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, store, provider, tool = fixture_runtime(tmp_path)
    text = "line-with-variable-data-123456789\n" * 3000 + "UNIQUE-END-OF-SNAPSHOT\n"

    async def reread(request: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        return {"html": text, "page_id": request["page_id"]}

    monkeypatch.setattr(tool, "resume_human", reread)
    events = [event async for event in runtime.start("test", model="test", instructions="test")]
    run_id = events[0].run_id
    _ = [event async for event in runtime.continue_human(run_id)]
    resumed = next(
        event for event in await store.load(run_id) if event.type == EventType.HUMAN_INPUT_RESUMED
    )
    ref = f"tool-event://{run_id}/{resumed.payload['call']['call_id']}"
    assert ref in str(provider.requests[1].items)
    assert "test-page" in str(provider.requests[1].items)
    # The small fixture window may evict the whole result via FIFO (the call still
    # carries page_id). Independently verify bounded delivery before that cleanup.
    projected = DefaultContextBuilder().build(reduce_run(await store.load(run_id)), [])
    delivered = next(item for item in projected.items
                     if item.kind == "tool_result"
                     and item.call_id == resumed.payload["call"]["call_id"])
    assert ref in (delivered.content or "")
    assert "test-page" in (delivered.content or "")
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)
    local = LocalToolResultStore(tmp_path / "results")
    reader, search = ReadToolResultTool(local, store), SearchToolResultTool(local, store)
    content = ""
    args: dict[str, Any] = {"ref": ref, "limit": 200}
    for _ in range(100):
        page = await reader.execute(args, context)
        content += page["content"]
        if not page["has_more"]:
            break
        args = {"ref": ref, "cursor": page["next_cursor"], "limit": 200}
    assert content == ResultView.from_text(resumed.payload["output"]).text
    matches = await search.execute({"ref": ref, "query": "UNIQUE-END-OF-SNAPSHOT"}, context)
    assert matches["matches"]
