from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType, SensitivityLevel
from my_agent.domain.models import (
    ApprovalDecision,
    ApprovalScope,
    ModelRequest,
    ModelResponse,
    RiskLevel,
    RunStatus,
    ToolCall,
    ToolIdempotency,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_events
from my_agent.storage.memory import InMemoryEventStore
from my_agent.tools.builtin.files import WriteTextFileTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class ScriptedProvider:
    name = "scripted"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = responses

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return self._responses.pop(0)


class RiskTool:
    def __init__(self, risk_level: RiskLevel) -> None:
        self.executions = 0
        self._risk_level = risk_level

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="risk_action",
            description="A controlled risky action.",
            input_schema={"type": "object", "additionalProperties": False},
            output_schema={"type": "object"},
            risk_level=self._risk_level,
            side_effect_type=ToolSideEffect.PROCESS,
            resource_scopes=["controlled:test"],
            idempotency=ToolIdempotency.KEYED,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, bool]:
        del arguments, context
        self.executions += 1
        return {"executed": True}


def build_runtime(
    tmp_path: Path,
    provider: ScriptedProvider,
    tools: list[WriteTextFileTool | RiskTool],
    *,
    auto_approve_workspace_writes: bool = False,
) -> tuple[AgentLoop, InMemoryEventStore]:
    registry = ToolRegistry(tools)
    store = InMemoryEventStore()
    return (
        AgentLoop(
            provider=provider,
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(auto_approve_workspace_writes=auto_approve_workspace_writes),
            event_store=store,
            options=RunOptions(workspace=tmp_path),
        ),
        store,
    )


async def collect(events: Any) -> list[Any]:
    return [event async for event in events]


@pytest.mark.asyncio
async def test_preview_binds_file_diff_and_rejects_stale_approval(tmp_path: Path) -> None:
    target = tmp_path / "note.txt"
    target.write_text("before\n", encoding="utf-8")
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="write-1",
                        name="write_text_file",
                        arguments={"path": "note.txt", "content": "after\n"},
                    )
                ]
            )
        ]
    )
    runtime, _ = build_runtime(tmp_path, provider, [WriteTextFileTool()])

    emitted = await collect(runtime.start("change note", model="test", instructions="safe"))
    state = reduce_events(emitted)
    assert state.status == RunStatus.PAUSED
    assert state.pending_action_preview is not None
    assert "-before" in (state.pending_action_preview.diff or "")
    assert "+after" in (state.pending_action_preview.diff or "")
    preview = next(event for event in emitted if event.type == EventType.TOOL_ACTION_PREVIEWED)
    assert preview.sensitivity == SensitivityLevel.RESTRICTED

    target.write_text("changed elsewhere\n", encoding="utf-8")
    with pytest.raises(ValueError, match="changed after preview"):
        await collect(
            runtime.resume(
                emitted[0].run_id,
                ApprovalDecision.APPROVE,
                action_digest=state.pending_action_preview.action_digest,
            )
        )
    assert target.read_text(encoding="utf-8") == "changed elsewhere\n"


@pytest.mark.asyncio
async def test_r1_conversation_authorization_is_reused_then_revoked(tmp_path: Path) -> None:
    calls = [
        ToolCall(
            call_id=f"write-{index}",
            name="write_text_file",
            arguments={"path": f"note-{index}.txt", "content": str(index)},
        )
        for index in range(1, 4)
    ]
    provider = ScriptedProvider(
        [
            ModelResponse(tool_calls=[calls[0]]),
            ModelResponse(final_text="one"),
            ModelResponse(tool_calls=[calls[1]]),
            ModelResponse(final_text="two"),
            ModelResponse(tool_calls=[calls[2]]),
        ]
    )
    runtime, store = build_runtime(tmp_path, provider, [WriteTextFileTool()])
    first = await collect(runtime.start("one", model="test", instructions="safe"))
    first_state = reduce_events(first)
    assert first_state.pending_action_preview is not None
    approved = await collect(
        runtime.resume(
            first[0].run_id,
            ApprovalDecision.APPROVE,
            action_digest=first_state.pending_action_preview.action_digest,
            scope=ApprovalScope.CONVERSATION,
        )
    )
    grant = next(event for event in approved if event.type == EventType.AUTHORIZATION_GRANTED)
    conversation_id = first[0].resolved_conversation_id

    second = await collect(
        runtime.follow_up(
            conversation_id,
            "two",
            model="test",
            instructions="safe",
        )
    )
    assert reduce_events(second).status == RunStatus.COMPLETED
    authorized = next(event for event in second if event.type == EventType.TOOL_AUTHORIZED)
    assert authorized.payload["authorization_event_id"] == str(grant.id)

    await collect(runtime.revoke_authorization(conversation_id, grant.id))
    third = await collect(
        runtime.follow_up(
            conversation_id,
            "three",
            model="test",
            instructions="safe",
        )
    )
    assert reduce_events(third).status == RunStatus.PAUSED
    all_events = await store.load_conversation(conversation_id)
    assert any(event.type == EventType.AUTHORIZATION_REVOKED for event in all_events)


@pytest.mark.asyncio
async def test_r3_requires_two_digest_bound_confirmations(tmp_path: Path) -> None:
    tool = RiskTool(RiskLevel.R3_DESTRUCTIVE)
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="danger", name="risk_action", arguments={})]
            ),
            ModelResponse(final_text="done"),
        ]
    )
    runtime, _ = build_runtime(tmp_path, provider, [tool])
    first = await collect(runtime.start("danger", model="test", instructions="safe"))
    first_state = reduce_events(first)
    assert first_state.pending_action_preview is not None

    confirmation = await collect(
        runtime.resume(
            first[0].run_id,
            ApprovalDecision.APPROVE,
            action_digest=first_state.pending_action_preview.action_digest,
        )
    )
    confirmation_state = reduce_events([*first, *confirmation])
    assert confirmation_state.status == RunStatus.PAUSED
    assert confirmation_state.pending_approval_stage == "confirmation"
    assert tool.executions == 0
    assert confirmation_state.pending_action_preview is not None

    completed = await collect(
        runtime.resume(
            first[0].run_id,
            ApprovalDecision.APPROVE,
            action_digest=confirmation_state.pending_action_preview.action_digest,
        )
    )
    assert any(event.type == EventType.TOOL_STARTED for event in completed)
    assert tool.executions == 1


@pytest.mark.asyncio
async def test_r2_cannot_be_promoted_to_conversation_authorization(tmp_path: Path) -> None:
    tool = RiskTool(RiskLevel.R2_EXTERNAL_OR_COMMAND)
    provider = ScriptedProvider(
        [ModelResponse(tool_calls=[ToolCall(call_id="external", name="risk_action", arguments={})])]
    )
    runtime, _ = build_runtime(tmp_path, provider, [tool])
    first = await collect(runtime.start("external", model="test", instructions="safe"))
    state = reduce_events(first)
    assert state.pending_action_preview is not None
    with pytest.raises(ValueError, match="limited to R1"):
        await collect(
            runtime.resume(
                first[0].run_id,
                ApprovalDecision.APPROVE,
                action_digest=state.pending_action_preview.action_digest,
                scope=ApprovalScope.CONVERSATION,
            )
        )
    assert tool.executions == 0
