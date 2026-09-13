from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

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
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class ScriptedProvider:
    name = "postgres-recovery-test"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = responses

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return self._responses.pop(0)


class MarkerTool:
    def __init__(self, marker: Path, *, supports_idempotency: bool) -> None:
        self._marker = marker
        self._supports_idempotency = supports_idempotency

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="marker",
            description="Write a marker for cross-process recovery verification.",
            input_schema={"type": "object", "additionalProperties": False},
            risk_level=(
                RiskLevel.R2_EXTERNAL_OR_COMMAND
                if self._supports_idempotency
                else RiskLevel.R0_READ_ONLY
            ),
            has_side_effects=True,
            supports_idempotency=self._supports_idempotency,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments
        self._marker.parent.mkdir(parents=True, exist_ok=True)
        with self._marker.open("a", encoding="utf-8") as stream:
            stream.write(f"{context.idempotency_key}\n")
        return "marker-written"


def build_runtime(
    database_url: str,
    workspace: Path,
    marker: Path,
    responses: list[ModelResponse],
    *,
    supports_idempotency: bool,
) -> tuple[AgentLoop, SqlAlchemyEventStore]:
    store = SqlAlchemyEventStore(database_url)
    registry = ToolRegistry([MarkerTool(marker, supports_idempotency=supports_idempotency)])
    runtime = AgentLoop(
        provider=ScriptedProvider(responses),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=workspace, max_turns=3),
    )
    return runtime, store


async def run_phase(phase: str, run_id: UUID, marker: Path) -> None:
    database_url = os.environ["MY_AGENT_TEST_POSTGRES_URL"]
    workspace = marker.parent
    call = ToolCall(call_id="marker-call", name="marker", arguments={})

    if phase == "prepare-approval":
        responses = [ModelResponse(tool_calls=[call])]
        idempotent = True
    elif phase == "resume-approval":
        responses = [ModelResponse(final_text="approved and completed")]
        idempotent = True
    elif phase in {"prepare-uncertain", "recover-uncertain"}:
        responses = [ModelResponse(final_text="manual review required")]
        idempotent = False
    else:
        raise ValueError(f"Unknown phase: {phase}")

    runtime, store = build_runtime(
        database_url,
        workspace,
        marker,
        responses,
        supports_idempotency=idempotent,
    )
    await store.initialize()
    try:
        if phase == "prepare-approval":
            events = [
                event
                async for event in runtime.start(
                    "write marker",
                    model="synthetic",
                    instructions="test",
                    run_id=run_id,
                )
            ]
            assert events[-1].type == EventType.RUN_PAUSED
        elif phase == "resume-approval":
            events = [event async for event in runtime.resume(run_id, ApprovalDecision.APPROVE)]
            assert events[-1].type == EventType.RUN_COMPLETED
        elif phase == "prepare-uncertain":
            model_call_id = uuid4()
            await store.append(
                run_id,
                EventType.RUN_STARTED,
                {
                    "input": "write marker",
                    "model": "synthetic",
                    "instructions": "test",
                    "provider": "postgres-recovery-test",
                },
                expected_sequence=0,
            )
            await store.append(
                run_id,
                EventType.MODEL_STARTED,
                {"turn": 1, "provider": "postgres-recovery-test", "model": "synthetic"},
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
                    "idempotency_key": f"{run_id}:marker-call",
                    "contract": {
                        "name": "marker",
                        "version": "test-v1",
                        "risk_level": "r0_read_only",
                        "side_effect_type": "none",
                        "resource_scopes": [],
                        "idempotency": "none",
                        "timeout_seconds": 30,
                        "max_concurrency": 1,
                        "retry": {"max_attempts": 1, "backoff_seconds": 0},
                        "max_result_bytes": 65_536,
                        "output_schema_sha256": "a" * 64,
                    },
                },
                expected_sequence=3,
            )
        else:
            events = [event async for event in runtime.recover(run_id)]
            suppressed = next(event for event in events if event.type == EventType.TOOL_FAILED)
            assert suppressed.payload["error_code"] == "duplicate_execution_suppressed"
            assert events[-1].type == EventType.RUN_COMPLETED
    finally:
        await store.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("phase")
    parser.add_argument("run_id", type=UUID)
    parser.add_argument("marker", type=Path)
    arguments = parser.parse_args()
    asyncio.run(run_phase(arguments.phase, arguments.run_id, arguments.marker))


if __name__ == "__main__":
    main()
