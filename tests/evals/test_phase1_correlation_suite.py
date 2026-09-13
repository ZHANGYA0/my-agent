from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ApprovalDecision,
    ModelRequest,
    ModelResponse,
    RiskLevel,
    ToolCall,
    ToolSpec,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.memory import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "correlation-eval"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = responses

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return self._responses.pop(0)


class _ApprovalTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="approval_tool",
            description="Eval-only approval tool.",
            input_schema={"type": "object", "additionalProperties": False},
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments, context
        return "executed"


def _runtime(
    tmp_path: Path, responses: list[ModelResponse], tools: list[Any]
) -> tuple[AgentLoop, InMemoryEventStore]:
    store = InMemoryEventStore()
    registry = ToolRegistry(tools)
    return (
        AgentLoop(
            provider=_Provider(responses),
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=store,
            options=RunOptions(workspace=tmp_path),
        ),
        store,
    )


async def _collect(generator: Any) -> list[Any]:
    return [event async for event in generator]


@pytest.mark.asyncio
async def test_versioned_correlation_cases(tmp_path: Path) -> None:
    path = Path(__file__).with_name("phase1_correlation_cases.json")
    cases: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)

    call = ToolCall(call_id="approval", name="approval_tool", arguments={})
    runtime, _ = _runtime(
        tmp_path,
        [ModelResponse(tool_calls=[call]), ModelResponse(final_text="denied safely")],
        [_ApprovalTool()],
    )
    first = await _collect(runtime.start("approval", model="test", instructions="safe"))
    model_started = next(event for event in first if event.type == EventType.MODEL_STARTED)
    model_completed = next(event for event in first if event.type == EventType.MODEL_COMPLETED)
    approval_id = next(
        event.approval_id
        for event in first
        if event.type == EventType.TOOL_APPROVAL_REQUIRED
    )
    run_id = first[0].run_id
    resumed = await _collect(runtime.resume(run_id, ApprovalDecision.DENY))
    denied = next(event for event in resumed if event.type == EventType.TOOL_DENIED)
    paused = next(event for event in first if event.type == EventType.RUN_PAUSED)

    interrupted_runtime, interrupted_store = _runtime(
        tmp_path, [ModelResponse(final_text="recovered")], []
    )
    interrupted_run_id = uuid4()
    interrupted_call_id = uuid4()
    await interrupted_store.append(
        interrupted_run_id,
        EventType.RUN_STARTED,
        {"input": "recover", "model": "test", "instructions": "safe"},
    )
    await interrupted_store.append(
        interrupted_run_id, EventType.TURN_STARTED, {"turn": 1}
    )
    await interrupted_store.append(
        interrupted_run_id,
        EventType.MODEL_STARTED,
        {"turn": 1, "provider": "test", "model": "test"},
        model_call_id=interrupted_call_id,
    )
    recovered = await _collect(interrupted_runtime.recover(interrupted_run_id))
    recovered_failure = recovered[0]
    recovered_completion = next(
        event for event in recovered if event.type == EventType.MODEL_COMPLETED
    )

    results = {
        "model_call_pair": model_started.model_call_id is not None
        and model_started.model_call_id == model_completed.model_call_id,
        "approval_pair": approval_id is not None
        and paused.approval_id == approval_id
        and denied.approval_id == approval_id,
        "interrupted_model": recovered_failure.type == EventType.MODEL_FAILED
        and recovered_failure.model_call_id == interrupted_call_id
        and recovered_completion.model_call_id != interrupted_call_id,
    }
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
