from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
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
from my_agent.runtime.reducer import reduce_events
from my_agent.storage.memory import InMemoryEventStore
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


def build_loop(
    tmp_path: Path, provider: ScriptedProvider, tools: list[Any]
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
    )
    return runtime, store


async def collect(generator: Any) -> list[Any]:
    return [event async for event in generator]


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
    state = reduce_events(await store.load(run_id))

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


@pytest.mark.asyncio
async def test_high_risk_tool_pauses_and_resumes(tmp_path: Path) -> None:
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
    paused = reduce_events(await store.load(run_id))
    assert paused.status == RunStatus.PAUSED
    assert paused.pending_tool_call is not None
    assert paused.pending_approval_id is not None
    approval_id = paused.pending_approval_id
    required = next(event for event in first if event.type == EventType.TOOL_APPROVAL_REQUIRED)
    run_paused = next(event for event in first if event.type == EventType.RUN_PAUSED)
    assert required.approval_id == approval_id
    assert run_paused.approval_id == approval_id

    resumed = await collect(runtime.resume(run_id, ApprovalDecision.APPROVE))
    approved = next(event for event in resumed if event.type == EventType.TOOL_APPROVED)
    assert approved.approval_id == approval_id
    completed = reduce_events(await store.load(run_id))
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

    paused = reduce_events(await store.load(run_id))
    assert paused.pending_approval_id is not None
    approval_id = paused.pending_approval_id
    resumed = await collect(runtime.resume(run_id, ApprovalDecision.DENY))
    denied = next(event for event in resumed if event.type == EventType.TOOL_DENIED)
    assert denied.approval_id == approval_id
    state = reduce_events(await store.load(run_id))

    assert state.status == RunStatus.COMPLETED
    assert provider.requests[-1].items[-1].is_error is True
