from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ApprovalDecision,
    ModelInputItem,
    ModelRequest,
    ModelResponse,
    RiskLevel,
    ToolCall,
    ToolSpec,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.policy.protocol import PolicyDecision, PolicyOutcome
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.command import RunCommandTool
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class ScriptedProvider:
    name = "scripted"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)


class FixedCompactor:
    def __init__(self) -> None:
        self.calls: list[list[ModelInputItem]] = []

    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        assert items
        self.calls.append(items)
        return ContextCompactionResult(
            replacement=ModelInputItem.message("system", "summary: preserve test"),
            summary={"goal": "preserve test"},
            prompt_version="test-v1",
            compactor="fixed",
            validation={"schema_valid": True},
        )


class NonIdempotentSideEffectTool:
    def __init__(self) -> None:
        self.executions = 0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="charge",
            description="Test side effect.",
            input_schema={
                "type": "object",
                "properties": {"amount": {"type": "number"}},
                "required": ["amount"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            has_side_effects=True,
            supports_idempotency=False,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments, context
        self.executions += 1
        return "charged"


class RecordingSandbox:
    def __init__(self) -> None:
        self.requests: list[CommandRequest] = []

    async def execute(self, request: CommandRequest) -> CommandResult:
        self.requests.append(request)
        return CommandResult(exit_code=0, stdout="ok", stderr="")


class ParallelReadTool:
    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0
        self.release = asyncio.Event()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="parallel_read",
            description="Read concurrently for testing.",
            input_schema={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            output_schema={"type": "string"},
            risk_level=RiskLevel.R0_READ_ONLY,
            max_concurrency=2,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del context
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        if self.active == 2:
            self.release.set()
        try:
            await asyncio.wait_for(self.release.wait(), timeout=1)
            return str(arguments["value"])
        finally:
            self.active -= 1


class PauseSecondPolicy:
    async def evaluate(
        self, spec: ToolSpec, call: ToolCall, context: ToolExecutionContext
    ) -> PolicyDecision:
        del spec, context
        if call.call_id == "second":
            return PolicyDecision(
                outcome=PolicyOutcome.REQUIRE_APPROVAL,
                reason="session policy requires approval",
            )
        return PolicyDecision(outcome=PolicyOutcome.ALLOW, reason="allowed")


def build_loop(
    tmp_path: Path,
    provider: ScriptedProvider,
    tools: list[Any],
    *,
    compactor: FixedCompactor | None = None,
    threshold: int | None = None,
) -> tuple[AgentLoop, InMemoryEventStore]:
    store = InMemoryEventStore()
    registry = ToolRegistry(tools)
    return (
        AgentLoop(
            provider=provider,
            context_builder=DefaultContextBuilder(),
            context_compactor=compactor,
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=store,
            options=RunOptions(
                workspace=tmp_path,
                context_management_v2=False,
                max_turns=5,
                compaction_threshold_tokens=threshold,
                compaction_keep_recent_items=2,
            ),
        ),
        store,
    )


async def collect(generator: Any) -> list[Any]:
    return [event async for event in generator]


@pytest.mark.asyncio
async def test_compaction_is_persisted_and_replayed_before_next_model_call(
    tmp_path: Path,
) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="call-1", name="echo", arguments={"text": "hi"})]
            ),
            ModelResponse(final_text="done"),
        ]
    )
    runtime, store = build_loop(
        tmp_path,
        provider,
        [EchoTool()],
        compactor=FixedCompactor(),
        threshold=1,
    )

    emitted = await collect(runtime.start("test", model="test", instructions="test"))
    compacted = next(event for event in emitted if event.type == EventType.CONTEXT_COMPACTED)

    assert compacted.payload["source"]["item_start"] == 0
    assert compacted.payload["source"]["item_end_exclusive"] == 1
    assert compacted.payload["source"]["item_count"] == 1
    assert compacted.payload["source"]["contains_summary"] is False
    assert len(compacted.payload["source"]["sha256"]) == 64
    assert compacted.payload["compactor"]["prompt_version"] == "test-v1"
    assert compacted.payload["validation"] == {"schema_valid": True}
    assert provider.requests[1].items[0].content == "summary: preserve test"
    assert provider.requests[1].items[0].role == "user"
    assert provider.requests[1].items[0].context_origin == "compacted_summary"
    assert (await store.load(emitted[0].run_id))[-1].type == EventType.RUN_COMPLETED


@pytest.mark.asyncio
async def test_repeated_compaction_never_summarizes_a_prior_summary(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="one", name="echo", arguments={"text": "1"})]
            ),
            ModelResponse(
                tool_calls=[ToolCall(call_id="two", name="echo", arguments={"text": "2"})]
            ),
            ModelResponse(final_text="done"),
        ]
    )
    compactor = FixedCompactor()
    runtime, _ = build_loop(
        tmp_path,
        provider,
        [EchoTool()],
        compactor=compactor,
        threshold=1,
    )

    emitted = await collect(runtime.start("test", model="test", instructions="test"))
    compacted = [event for event in emitted if event.type == EventType.CONTEXT_COMPACTED]

    assert len(compacted) == 2
    assert all(
        item.context_origin == "original"
        for compaction_input in compactor.calls
        for item in compaction_input
    )
    assert all(event.payload["nesting_depth"] == 1 for event in compacted)


@pytest.mark.asyncio
async def test_invalid_tool_arguments_fail_before_execution(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="bad", name="echo", arguments={"wrong": "x"})]
            ),
            ModelResponse(final_text="handled"),
        ]
    )
    runtime, _ = build_loop(tmp_path, provider, [EchoTool()])

    emitted = await collect(runtime.start("test", model="test", instructions="test"))
    failed = next(event for event in emitted if event.type == EventType.TOOL_FAILED)

    assert failed.payload["error_code"] == "invalid_arguments"
    assert EventType.TOOL_STARTED not in [event.type for event in emitted]


@pytest.mark.asyncio
async def test_approved_command_streams_correlated_progress_with_contract_snapshot(
    tmp_path: Path,
) -> None:
    sandbox = RecordingSandbox()
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="command-1",
                        name="run_command",
                        arguments={"executable": "safe-program", "arguments": ["PRIVATE"]},
                    )
                ]
            ),
            ModelResponse(final_text="done"),
        ]
    )
    runtime, _ = build_loop(tmp_path, provider, [RunCommandTool(sandbox)])

    paused = await collect(runtime.start("test", model="test", instructions="safe"))
    state = reduce_run(paused)
    assert state.pending_action_preview is not None
    resumed = await collect(
        runtime.resume(
            paused[0].run_id,
            ApprovalDecision.APPROVE,
            action_digest=state.pending_action_preview.action_digest,
        )
    )
    types = [event.type for event in resumed]

    assert types.index(EventType.TOOL_APPROVED) < types.index(EventType.TOOL_STARTED)
    progress_positions = [
        index for index, event_type in enumerate(types) if event_type == EventType.TOOL_PROGRESS
    ]
    assert len(progress_positions) == 2
    assert types.index(EventType.TOOL_STARTED) < progress_positions[0]
    assert progress_positions[-1] < types.index(EventType.TOOL_COMPLETED)
    assert types.index(EventType.TOOL_COMPLETED) < types.index(EventType.RUN_COMPLETED)

    started = next(event for event in resumed if event.type == EventType.TOOL_STARTED)
    contract = started.payload["contract"]
    assert contract["name"] == "run_command"
    assert contract["version"] == "1"
    assert contract["risk_level"] == "r2_external_or_command"
    assert contract["side_effect_type"] == "process"
    assert contract["timeout_seconds"] == 600
    assert len(contract["output_schema_sha256"]) == 64
    progress = [event for event in resumed if event.type == EventType.TOOL_PROGRESS]
    assert [event.payload["progress"]["completed"] for event in progress] == [0, 1]
    assert all(event.payload["call_id"] == "command-1" for event in progress)
    assert "PRIVATE" not in repr([event.payload for event in progress])
    assert len(sandbox.requests) == 1


@pytest.mark.asyncio
async def test_independent_r0_calls_execute_in_parallel_with_ordered_events(
    tmp_path: Path,
) -> None:
    tool = ParallelReadTool()
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(call_id="first", name="parallel_read", arguments={"value": "a"}),
                    ToolCall(call_id="second", name="parallel_read", arguments={"value": "b"}),
                ]
            ),
            ModelResponse(final_text="done"),
        ]
    )
    runtime, store = build_loop(tmp_path, provider, [tool])

    emitted = await collect(runtime.start("test", model="test", instructions="safe"))
    persisted = await store.load(emitted[0].run_id)

    assert tool.max_active == 2
    assert [event.sequence for event in emitted] == sorted(event.sequence for event in emitted)
    assert sum(event.type == EventType.TOOL_STARTED for event in emitted) == 2
    assert sum(event.type == EventType.TOOL_COMPLETED for event in emitted) == 2
    assert persisted[-1].type == EventType.RUN_COMPLETED


@pytest.mark.asyncio
async def test_parallel_candidates_all_pass_policy_before_any_tool_starts(
    tmp_path: Path,
) -> None:
    tool = ParallelReadTool()
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(call_id="first", name="parallel_read", arguments={"value": "a"}),
                    ToolCall(call_id="second", name="parallel_read", arguments={"value": "b"}),
                ]
            )
        ]
    )
    runtime, _ = build_loop(tmp_path, provider, [tool])
    runtime._policy = PauseSecondPolicy()

    emitted = await collect(runtime.start("test", model="test", instructions="safe"))

    assert emitted[-1].type == EventType.RUN_PAUSED
    assert EventType.TOOL_STARTED not in [event.type for event in emitted]
    assert tool.max_active == 0


@pytest.mark.asyncio
async def test_recovery_suppresses_duplicate_non_idempotent_side_effect(
    tmp_path: Path,
) -> None:
    tool = NonIdempotentSideEffectTool()
    provider = ScriptedProvider([ModelResponse(final_text="manual review required")])
    runtime, store = build_loop(tmp_path, provider, [tool])
    run_id: UUID = uuid4()
    model_call_id = uuid4()
    call = ToolCall(call_id="charge-1", name="charge", arguments={"amount": 10})
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "charge", "model": "test", "instructions": "test"},
        expected_sequence=0,
    )
    await store.append(
        run_id,
        EventType.MODEL_STARTED,
        {"turn": 1, "provider": "test", "model": "test"},
        expected_sequence=1,
        model_call_id=model_call_id,
    )
    await store.append(
        run_id,
        EventType.MODEL_COMPLETED,
        {"tool_calls": [call.model_dump(mode="json")]},
        expected_sequence=2,
        model_call_id=model_call_id,
    )
    await store.append(
        run_id,
        EventType.TOOL_STARTED,
        {
            "call": call.model_dump(mode="json"),
            "idempotency_key": f"{run_id}:charge-1",
            "contract": runtime._tool_contract_snapshot(tool.spec),
        },
        expected_sequence=3,
    )

    emitted = await collect(runtime.recover(run_id))
    suppressed = next(event for event in emitted if event.type == EventType.TOOL_FAILED)

    assert suppressed.payload["error_code"] == "duplicate_execution_suppressed"
    assert suppressed.payload["idempotency_key"] == f"{run_id}:charge-1"
    assert tool.executions == 0


@pytest.mark.asyncio
async def test_recovery_stops_when_effective_tool_contract_changed(tmp_path: Path) -> None:
    tool = NonIdempotentSideEffectTool()
    provider = ScriptedProvider([ModelResponse(final_text="manual review required")])
    runtime, store = build_loop(tmp_path, provider, [tool])
    run_id: UUID = uuid4()
    model_call_id = uuid4()
    call = ToolCall(call_id="charge-drift", name="charge", arguments={"amount": 10})
    contract = runtime._tool_contract_snapshot(tool.spec)
    contract["version"] = "older-contract"
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "charge", "model": "test", "instructions": "test"},
    )
    await store.append(
        run_id,
        EventType.MODEL_STARTED,
        {"turn": 1, "provider": "test", "model": "test"},
        model_call_id=model_call_id,
    )
    await store.append(
        run_id,
        EventType.MODEL_COMPLETED,
        {"tool_calls": [call.model_dump(mode="json")]},
        model_call_id=model_call_id,
    )
    await store.append(
        run_id,
        EventType.TOOL_STARTED,
        {
            "call": call.model_dump(mode="json"),
            "idempotency_key": f"{run_id}:charge-drift",
            "contract": contract,
        },
    )

    emitted = await collect(runtime.recover(run_id))
    failed = next(event for event in emitted if event.type == EventType.TOOL_FAILED)

    assert failed.payload["error_code"] == "contract_changed_on_recovery"
    assert failed.payload["prior_started_event_id"]
    assert tool.executions == 0


@pytest.mark.asyncio
async def test_recovery_closes_interrupted_model_call_before_retry(tmp_path: Path) -> None:
    provider = ScriptedProvider([ModelResponse(final_text="recovered")])
    runtime, store = build_loop(tmp_path, provider, [])
    run_id = uuid4()
    interrupted_call_id = uuid4()
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "recover", "model": "test", "instructions": "safe"},
    )
    await store.append(run_id, EventType.TURN_STARTED, {"turn": 1})
    await store.append(
        run_id,
        EventType.MODEL_STARTED,
        {"turn": 1, "provider": "test", "model": "test"},
        model_call_id=interrupted_call_id,
    )

    emitted = await collect(runtime.recover(run_id))

    interrupted = emitted[0]
    assert interrupted.type == EventType.MODEL_FAILED
    assert interrupted.model_call_id == interrupted_call_id
    assert interrupted.payload["category"] == "interrupted"
    completed = [event for event in emitted if event.type == EventType.MODEL_COMPLETED]
    assert len(completed) == 1
    assert completed[0].model_call_id is not None
    assert completed[0].model_call_id != interrupted_call_id


@pytest.mark.asyncio
async def test_recovery_restores_pause_after_approval_required_crash(tmp_path: Path) -> None:
    provider = ScriptedProvider([])
    runtime, store = build_loop(tmp_path, provider, [EchoTool()])
    run_id = uuid4()
    model_call_id = uuid4()
    approval_id = uuid4()
    call = ToolCall(call_id="approval-crash", name="echo", arguments={"text": "safe"})
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "recover", "model": "test", "instructions": "safe"},
    )
    await store.append(run_id, EventType.TURN_STARTED, {"turn": 1})
    await store.append(
        run_id,
        EventType.MODEL_STARTED,
        {"turn": 1, "provider": "test", "model": "test"},
        model_call_id=model_call_id,
    )
    await store.append(
        run_id,
        EventType.MODEL_COMPLETED,
        {"tool_calls": [call.model_dump(mode="json")]},
        model_call_id=model_call_id,
    )
    await store.append(run_id, EventType.TURN_COMPLETED, {"turn": 1})
    await store.append(
        run_id,
        EventType.TOOL_PROPOSED,
        {"call": call.model_dump(mode="json")},
    )
    digest = "a" * 64
    preview = {
        "summary": "Echo safe text.",
        "details": {},
        "diff": None,
        "action_digest": digest,
    }
    await store.append(
        run_id,
        EventType.TOOL_ACTION_PREVIEWED,
        {"call": call.model_dump(mode="json"), "preview": preview, "action_digest": digest},
    )
    await store.append(
        run_id,
        EventType.TOOL_APPROVAL_REQUIRED,
        {
            "call": call.model_dump(mode="json"),
            "reason": "approval",
            "stage": "approval",
            "preview": preview,
            "action_digest": digest,
        },
        approval_id=approval_id,
    )

    emitted = await collect(runtime.recover(run_id))

    assert len(emitted) == 1
    assert emitted[0].type == EventType.RUN_PAUSED
    assert emitted[0].approval_id == approval_id
    state = reduce_run(await store.load(run_id))
    assert state.pending_approval_id == approval_id
