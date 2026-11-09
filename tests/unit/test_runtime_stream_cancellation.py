"""Actual Runtime cancellation facts,not a model-quality or benchmark-score test."""

import asyncio

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ApprovalDecision,
    ModelResponse,
    RiskLevel,
    RunStatus,
    ToolCall,
    ToolSpec,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class Model:
    name = "local-scripted-no-HTTP"

    def __init__(self):
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        if self.calls > 1:
            raise AssertionError("No model continuation after cancellation allowed")
        return ModelResponse(
            tool_calls=[ToolCall(call_id="local-blocking-call", name="blocking", arguments={})]
        )


class Blocking:
    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.run_id = None

    @property
    def spec(self):
        return ToolSpec(
            name="blocking",
            description="Bounded local lifecycle fixture",
            input_schema={"type": "object"},
            risk_level=RiskLevel.R0_READ_ONLY,
        )

    async def execute(self, arguments, context):
        self.run_id = context.run_id
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.cancelled.set()


async def setup(tmp_path):
    tool = Blocking()
    model = Model()
    store = InMemoryEventStore()
    registry = ToolRegistry([tool])
    loop = AgentLoop(
        provider=model,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_turns=2),
    )
    return loop, store, tool, model


@pytest.mark.asyncio
async def test_cancelled_consumer_records_interrupted_tool_before_run_cancel(tmp_path):
    loop, store, tool, model = await setup(tmp_path)

    async def consume():
        return [
            e
            async for e in loop.start(
                "Ordinary independent task", model="fixture", instructions="No external actions"
            )
        ]

    task = asyncio.create_task(consume())
    await asyncio.wait_for(tool.started.wait(), 2)
    with pytest.raises(ValueError, match="tool execution is active"):
        await loop.cancel(tool.run_id)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert tool.cancelled.is_set()
    events = await store.load(tool.run_id)
    failed = [e for e in events if e.type == EventType.TOOL_FAILED]
    assert len(failed) == 1, "Interrupted execution must have one durable outcome"
    assert failed[0].payload["error_code"] == "execution_interrupted"
    assert "unknown" in failed[0].payload["output"].lower()
    event = await loop.cancel(tool.run_id)
    assert event.type == EventType.RUN_CANCELLED
    assert (await loop.cancel(tool.run_id)).id == event.id
    assert reduce_run(await store.load(tool.run_id)).status == RunStatus.CANCELLED
    assert model.calls == 1


@pytest.mark.asyncio
async def test_closing_direct_execution_generator_closes_tool_fact_without_replay(tmp_path):
    loop, store, _tool, model = await setup(tmp_path)
    # Pause a task after its durable tool.started event,then explicitly close the
    # consumer generator. This models generator cleanup at a caller's hard deadline.
    stream = loop.start(
        "Ordinary independent task", model="fixture", instructions="No external actions"
    )
    run_id = None
    async for event in stream:
        run_id = event.run_id
        if event.type == EventType.TOOL_STARTED:
            break
    # Close the public stream and force async generator cleanup to run before audit.
    await stream.aclose()
    for _ in range(20):
        await asyncio.sleep(0.01)
        if not loop._tool_execution_active(await store.load(run_id)):
            break
    assert not loop._tool_execution_active(await store.load(run_id))
    await loop.cancel(run_id)
    assert model.calls == 1


@pytest.mark.asyncio
async def test_public_stream_close_is_synchronous_even_before_tool_body_starts(tmp_path):
    loop, store, tool, model = await setup(tmp_path)
    stream = loop.start("Independent fixture", model="fixture", instructions="Local only")
    async for e in stream:
        if e.type == EventType.TOOL_STARTED:
            break
    await stream.aclose()
    events = await store.load(e.run_id)
    assert not loop._tool_execution_active(events)
    assert not tool.started.is_set()
    assert len([e for e in events if e.type == EventType.TOOL_FAILED]) == 1
    await loop.cancel(e.run_id)
    assert model.calls == 1


@pytest.mark.asyncio
async def test_resume_approval_timeout_settles_tool_before_cancel(tmp_path):
    loop, store, tool, model = await setup(tmp_path)

    class ApprovedBlocking(Blocking):
        @property
        def spec(self):
            return ToolSpec(
                name="blocking",
                description="Local approved fixture",
                input_schema={"type": "object"},
                risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            )

    tool = ApprovedBlocking()
    registry = ToolRegistry([tool])
    loop._registry = registry
    loop._executor = DefaultToolExecutor(registry)
    first = [
        e
        async for e in loop.start("Independent fixture", model="fixture", instructions="Local only")
    ]
    approval = next(e for e in first if e.type == EventType.TOOL_APPROVAL_REQUIRED)

    async def consume():
        return [
            e
            async for e in loop.resume(
                approval.run_id,
                ApprovalDecision.APPROVE,
                action_digest=approval.payload["action_digest"],
            )
        ]

    task = asyncio.create_task(consume())
    await asyncio.wait_for(tool.started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert tool.cancelled.is_set()
    events = await store.load(approval.run_id)
    assert not loop._tool_execution_active(events)
    assert len([e for e in events if e.type == EventType.TOOL_FAILED]) == 1
    assert (await loop.cancel(approval.run_id)).type == EventType.RUN_CANCELLED
    assert model.calls == 1


@pytest.mark.asyncio
async def test_parallel_tools_cancel_once_each_no_continuation(tmp_path):
    loop, store, tool, model = await setup(tmp_path)

    class TwoModel(Model):
        async def generate(self, request):
            self.calls += 1
            assert self.calls == 1
            return ModelResponse(
                tool_calls=[
                    ToolCall(call_id=i, name="blocking", arguments={}) for i in ("first", "second")
                ]
            )

    model = TwoModel()
    loop._provider = model
    both_started = asyncio.Event()
    started_calls = set()

    async def consume():
        async for event in loop.start(
            "Independent fixture", model="fixture", instructions="Local only"
        ):
            if event.type == EventType.TOOL_STARTED:
                started_calls.add(event.payload["call"]["call_id"])
                if len(started_calls) == 2:
                    both_started.set()

    task = asyncio.create_task(consume())
    await asyncio.wait_for(tool.started.wait(), 2)
    # Wait for both independent tool-start facts before cancelling their owner.
    await asyncio.wait_for(both_started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    events = await store.load(tool.run_id)
    assert not loop._tool_execution_active(events)
    failed = [e for e in events if e.type == EventType.TOOL_FAILED]
    assert sorted(e.payload["call"]["call_id"] for e in failed) == ["first", "second"]
    assert all(e.payload["error_code"] == "execution_interrupted" for e in failed)
    await loop.cancel(tool.run_id)
    assert model.calls == 1


@pytest.mark.asyncio
async def test_close_after_completed_tool_does_not_invent_failure(tmp_path):
    loop, store, tool, model = await setup(tmp_path)

    class Instant(Blocking):
        async def execute(self, arguments, context):
            return "Completed local work"

    tool = Instant()
    registry = ToolRegistry([tool])
    loop._registry = registry
    loop._executor = DefaultToolExecutor(registry)
    stream = loop.start("Independent fixture", model="fixture", instructions="Local only")
    async for e in stream:
        if e.type == EventType.TOOL_COMPLETED:
            break
    await stream.aclose()
    events = await store.load(e.run_id)
    assert len([e for e in events if e.type == EventType.TOOL_COMPLETED]) == 1
    assert not [e for e in events if e.type == EventType.TOOL_FAILED]
    assert model.calls == 1
