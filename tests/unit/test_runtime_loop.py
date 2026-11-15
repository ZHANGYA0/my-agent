from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.instructions import InstructionAssembler
from my_agent.domain.events import EventType, SensitivityLevel
from my_agent.domain.models import (
    ApprovalDecision,
    ModelRequest,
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
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class ScriptedProvider:
    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    @property
    def name(self) -> str:
        return "scripted"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)


class HighRiskEcho:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="high_risk_echo",
            description="Test-only high-risk echo.",
            input_schema={"type": "object"},
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del context
        return str(arguments["text"])


class BlockingReadTool:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.run_id: UUID | None = None

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="blocking_read",
            description="Test-only blocking read.",
            input_schema={"type": "object"},
            risk_level=RiskLevel.R0_READ_ONLY,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments
        self.run_id = context.run_id
        self.started.set()
        await self.release.wait()
        return "read complete"


def build_loop(
    tmp_path: Path,
    provider: ScriptedProvider,
    tools: list[Any],
    *,
    instruction_assembler: InstructionAssembler | None = None,
) -> tuple[AgentLoop, InMemoryEventStore]:
    store = InMemoryEventStore()
    registry = ToolRegistry(tools)
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_turns=5),
        instruction_assembler=instruction_assembler,
    )
    return runtime, store


async def collect(generator: Any) -> list[Any]:
    return [event async for event in generator]


@pytest.mark.asyncio
async def test_approval_resume_after_midnight_keeps_original_date_snapshot(tmp_path: Path) -> None:
    zone = timezone(timedelta(hours=8), "Asia/Shanghai")
    clock = [datetime(2034, 6, 1, 23, 59, tzinfo=zone)]
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="date-risk",
                        name="high_risk_echo",
                        arguments={"text": "test"},
                    )
                ]
            ),
            ModelResponse(final_text="finished"),
        ]
    )
    runtime, store = build_loop(
        tmp_path,
        provider,
        [HighRiskEcho()],
        instruction_assembler=InstructionAssembler(now=lambda: clock[0]),
    )
    emitted = await collect(runtime.start("lookup", model="test", instructions="safe"))
    paused = reduce_run(await store.load(emitted[0].run_id))
    assert paused.status == RunStatus.PAUSED
    clock[0] += timedelta(minutes=2)
    await collect(runtime.resume(paused.run_id, ApprovalDecision.DENY))
    assert len(provider.requests) == 2
    assert all("Current date: 2034-06-01" in r.instructions for r in provider.requests)
    assert provider.requests[0].instructions == provider.requests[1].instructions


@pytest.mark.asyncio
async def test_loop_calls_tool_and_returns_final_answer(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="call-1", name="echo", arguments={"text": "hi"})]
            ),
            ModelResponse(final_text="done"),
        ]
    )
    runtime, store = build_loop(tmp_path, provider, [EchoTool()])

    emitted = await collect(runtime.start("test", model="test-model", instructions="test"))
    run_id: UUID = emitted[0].run_id
    state = reduce_run(await store.load(run_id))

    assert state.status == RunStatus.COMPLETED
    assert state.output == "done"
    assert state.turns == 2
    assert provider.requests[1].items[-1].kind == "tool_result"
    assert provider.requests[1].items[-1].content == "hi"
    assert EventType.TOOL_COMPLETED in [event.type for event in emitted]
    model_events = [
        event
        for event in emitted
        if event.type
        in {EventType.MODEL_STARTED, EventType.MODEL_COMPLETED, EventType.MODEL_FAILED}
    ]
    assert all(event.model_call_id is not None for event in model_events)
    assert [event.model_call_id for event in model_events] == [
        model_events[0].model_call_id,
        model_events[0].model_call_id,
        model_events[2].model_call_id,
        model_events[2].model_call_id,
    ]
    assert model_events[0].model_call_id != model_events[2].model_call_id
    first_started = next(event for event in emitted if event.type == EventType.MODEL_STARTED)
    assert first_started.sensitivity == SensitivityLevel.SENSITIVE
    request_payload = first_started.payload["request"]
    assert request_payload["instructions"] == "test"
    assert request_payload["items"][0]["role"] == "user"
    assert request_payload["items"][0]["content"] == "test"
    assert any(tool["name"] == "echo" for tool in request_payload["tools"])
    second_started = [event for event in emitted if event.type == EventType.MODEL_STARTED][1]
    assert "tool_result" in [item["kind"] for item in second_started.payload["request"]["items"]]


@pytest.mark.asyncio
async def test_tool_turn_public_text_survives_next_request_and_replay(tmp_path: Path) -> None:
    checkpoint = "Selected candidate B from the verified source; next check its timestamp."
    provider = ScriptedProvider(
        [
            ModelResponse(
                final_text=checkpoint,
                reasoning="compare the recorded candidates",
                tool_calls=[ToolCall(call_id="next-1", name="echo", arguments={"text": "record"})],
            ),
            ModelResponse(final_text="finished"),
        ]
    )
    runtime, store = build_loop(tmp_path, provider, [EchoTool()])
    emitted = await collect(runtime.start("multi-step lookup", model="test", instructions="safe"))
    next_items = provider.requests[1].items
    assert [item.kind for item in next_items] == [
        "message",
        "reasoning",
        "message",
        "tool_call",
        "tool_result",
    ]
    assert next_items[2].content == checkpoint
    assert next_items[2].phase == "commentary"
    replay = reduce_run(await store.load(emitted[0].run_id))
    assert replay.output == "finished"
    assert [item.content for item in replay.items if item.kind == "message"] == [
        "multi-step lookup",
        checkpoint,
        "finished",
    ]
    assert len([event for event in emitted if event.type == EventType.MESSAGE_COMPLETED]) == 1


@pytest.mark.asyncio
async def test_tool_turn_public_text_survives_pause_resume_without_becoming_output(
    tmp_path: Path,
) -> None:
    checkpoint = "The source selection is complete; this action requires approval."
    provider = ScriptedProvider(
        [
            ModelResponse(
                final_text=checkpoint,
                tool_calls=[
                    ToolCall(
                        call_id="risk-1",
                        name="high_risk_echo",
                        arguments={"text": "allowed"},
                    )
                ],
            ),
            ModelResponse(final_text="finished"),
        ]
    )
    runtime, store = build_loop(tmp_path, provider, [HighRiskEcho()])
    emitted = await collect(runtime.start("lookup", model="test", instructions="safe"))
    paused = reduce_run(await store.load(emitted[0].run_id))
    assert paused.output is None
    assert [item.content for item in paused.items if item.role == "assistant"] == [checkpoint]
    await collect(runtime.resume(paused.run_id, ApprovalDecision.DENY))
    assert [item.content for item in provider.requests[1].items if item.role == "assistant"] == [
        checkpoint,
    ]


@pytest.mark.asyncio
async def test_loop_passes_reasoning_back_before_tool_calls(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                reasoning="need echo",
                reasoning_id="rs_1",
                tool_calls=[ToolCall(call_id="call-1", name="echo", arguments={"text": "hi"})],
            ),
            ModelResponse(reasoning="done thinking", final_text="done"),
        ]
    )
    runtime, store = build_loop(tmp_path, provider, [EchoTool()])

    emitted = await collect(runtime.start("test", model="test-model", instructions="test"))
    state = reduce_run(await store.load(emitted[0].run_id))
    kinds = [item.kind for item in provider.requests[1].items]

    assert state.status == RunStatus.COMPLETED
    assert "reasoning" in kinds
    reasoning_index = kinds.index("reasoning")
    assert provider.requests[1].items[reasoning_index].content == "need echo"
    assert provider.requests[1].items[reasoning_index].item_id == "rs_1"
    assert kinds[reasoning_index + 1] == "tool_call"
    reasoning_deltas = [
        event
        for event in emitted
        if event.type == EventType.MESSAGE_DELTA and event.payload.get("kind") == "reasoning"
    ]
    assert [event.payload["delta"] for event in reasoning_deltas] == ["need echo", "done thinking"]

    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="call-risk",
                        name="high_risk_echo",
                        arguments={"text": "approved output"},
                    )
                ]
            ),
            ModelResponse(final_text="resumed"),
        ]
    )
    runtime, store = build_loop(tmp_path, provider, [HighRiskEcho()])

    first = await collect(runtime.start("test", model="test-model", instructions="test"))
    run_id = first[0].run_id
    paused = reduce_run(await store.load(run_id))
    assert paused.status == RunStatus.PAUSED
    assert paused.pending_tool_call is not None
    assert paused.pending_approval_id is not None
    approval_id = paused.pending_approval_id
    required = next(event for event in first if event.type == EventType.TOOL_APPROVAL_REQUIRED)
    run_paused = next(event for event in first if event.type == EventType.RUN_PAUSED)
    assert required.approval_id == approval_id
    assert run_paused.approval_id == approval_id

    assert paused.pending_action_preview is not None
    resumed = await collect(
        runtime.resume(
            run_id,
            ApprovalDecision.APPROVE,
            action_digest=paused.pending_action_preview.action_digest,
        )
    )
    approved = next(event for event in resumed if event.type == EventType.TOOL_APPROVED)
    assert approved.approval_id == approval_id
    completed = reduce_run(await store.load(run_id))
    assert completed.status == RunStatus.COMPLETED
    assert completed.output == "resumed"
    assert completed.pending_approval_id is None


@pytest.mark.asyncio
async def test_denied_tool_becomes_error_result(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(call_id="call-risk", name="high_risk_echo", arguments={"text": "x"})
                ]
            ),
            ModelResponse(final_text="handled denial"),
        ]
    )
    runtime, store = build_loop(tmp_path, provider, [HighRiskEcho()])
    first = await collect(runtime.start("test", model="test-model", instructions="test"))
    run_id = first[0].run_id

    paused = reduce_run(await store.load(run_id))
    assert paused.pending_approval_id is not None
    approval_id = paused.pending_approval_id
    resumed = await collect(runtime.resume(run_id, ApprovalDecision.DENY))
    denied = next(event for event in resumed if event.type == EventType.TOOL_DENIED)
    assert denied.approval_id == approval_id
    state = reduce_run(await store.load(run_id))

    assert state.status == RunStatus.COMPLETED
    assert provider.requests[-1].items[-1].is_error is True


@pytest.mark.asyncio
async def test_cancel_paused_approval_never_executes_tool(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="cancel-risk",
                        name="high_risk_echo",
                        arguments={"text": "must not execute"},
                    )
                ]
            )
        ]
    )
    runtime, store = build_loop(tmp_path, provider, [HighRiskEcho()])
    first = await collect(runtime.start("test", model="test", instructions="safe"))

    await runtime.cancel(first[0].run_id)
    events = await store.load(first[0].run_id)
    state = reduce_run(events)

    assert state.status == RunStatus.CANCELLED
    assert state.pending_approval_id is None
    assert EventType.TOOL_STARTED not in [event.type for event in events]


@pytest.mark.asyncio
async def test_cancel_rejects_active_tool_without_poisoning_run(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="blocking", name="blocking_read", arguments={})]
            ),
            ModelResponse(final_text="finished safely"),
        ]
    )
    tool = BlockingReadTool()
    runtime, store = build_loop(tmp_path, provider, [tool])
    running = asyncio.create_task(collect(runtime.start("test", model="test", instructions="safe")))
    await asyncio.wait_for(tool.started.wait(), timeout=1)
    assert tool.run_id is not None

    with pytest.raises(ValueError, match="tool execution is active"):
        await runtime.cancel(tool.run_id)

    tool.release.set()
    await asyncio.wait_for(running, timeout=1)
    events = await store.load(tool.run_id)
    state = reduce_run(events)
    assert state.status == RunStatus.COMPLETED
    assert state.output == "finished safely"
    assert EventType.RUN_CANCELLED not in [event.type for event in events]


@pytest.mark.asyncio
async def test_steering_waits_for_active_tool_result_before_application(
    tmp_path: Path,
) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="blocking", name="blocking_read", arguments={})]
            ),
            ModelResponse(final_text="steered after tool"),
        ]
    )
    tool = BlockingReadTool()
    runtime, store = build_loop(tmp_path, provider, [tool])
    running = asyncio.create_task(collect(runtime.start("test", model="test", instructions="safe")))
    await asyncio.wait_for(tool.started.wait(), timeout=1)
    assert tool.run_id is not None

    requested = await runtime.steer(tool.run_id, "use the completed result safely")
    before_release = await store.load(tool.run_id)
    assert before_release[-1].id == requested.id
    assert EventType.STEERING_APPLIED not in [event.type for event in before_release]

    tool.release.set()
    await asyncio.wait_for(running, timeout=1)
    events = await store.load(tool.run_id)
    completed_index = next(
        index for index, event in enumerate(events) if event.type == EventType.TOOL_COMPLETED
    )
    applied_index = next(
        index for index, event in enumerate(events) if event.type == EventType.STEERING_APPLIED
    )
    assert completed_index < applied_index
    assert provider.requests[1].items[-1].content == "use the completed result safely"


@pytest.mark.asyncio
async def test_steering_while_paused_does_not_approve_or_execute_tool(
    tmp_path: Path,
) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="paused-steer",
                        name="high_risk_echo",
                        arguments={"text": "must remain gated"},
                    )
                ]
            ),
            ModelResponse(final_text="handled after denial"),
        ]
    )
    runtime, store = build_loop(tmp_path, provider, [HighRiskEcho()])
    paused_events = await collect(runtime.start("test", model="test", instructions="safe"))
    run_id = paused_events[0].run_id

    requested = await runtime.steer(run_id, "do not broaden permissions")
    queued = await store.load(run_id)
    queued_state = reduce_run(queued)
    assert queued[-1].id == requested.id
    assert queued_state.status == RunStatus.PAUSED
    assert EventType.TOOL_APPROVED not in [event.type for event in queued]
    assert EventType.TOOL_STARTED not in [event.type for event in queued]

    await collect(runtime.resume(run_id, ApprovalDecision.DENY))
    final = await store.load(run_id)
    assert EventType.TOOL_STARTED not in [event.type for event in final]
    assert provider.requests[1].items[-1].content == "do not broaden permissions"
