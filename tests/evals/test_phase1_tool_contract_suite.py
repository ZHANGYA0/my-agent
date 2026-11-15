from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelInputItem,
    ModelRequest,
    ModelResponse,
    RiskLevel,
    ToolCall,
    ToolRetryPolicy,
    ToolSpec,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.results import ReadToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


class _Provider:
    name = "eval-provider"

    def __init__(self) -> None:
        self.responses = [
            ModelResponse(tool_calls=[ToolCall(call_id="large-1", name="eval_tool")]),
            ModelResponse(final_text="done"),
        ]

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return self.responses.pop(0)


class _EvalTool:
    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0
        self.calls = 0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="eval_tool",
            version="eval-v1",
            description="Evaluate tool contracts.",
            input_schema={"type": "object", "additionalProperties": False},
            output_schema={"type": "string"},
            risk_level=RiskLevel.R0_READ_ONLY,
            timeout_seconds=1,
            max_concurrency=1,
            retry=ToolRetryPolicy(max_attempts=2),
            max_result_bytes=1_024,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments
        self.calls += 1
        if self.calls == 1:
            raise OSError("transient")
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await context.report_progress(
                ToolProgress(completed=1, total=2, unit="step", message="safe")
            )
            await asyncio.sleep(0.01)
            await context.report_progress(
                ToolProgress(completed=2, total=2, unit="step", message="done")
            )
            return "preview-" + ("x" * 2_000) + "-outside-preview"
        finally:
            self.active -= 1


@pytest.mark.asyncio
async def test_versioned_tool_contract_cases(tmp_path: Path) -> None:
    cases: list[dict[str, Any]] = decode_tool_result(
        Path(__file__).with_name("phase1_tool_contract_cases.json").read_text(encoding="utf-8")
    )
    tool = _EvalTool()
    result_store = LocalToolResultStore(tmp_path / "results")
    event_store = InMemoryEventStore()
    registry = ToolRegistry([tool, ReadToolResultTool(result_store, event_store)])
    executor = DefaultToolExecutor(registry, result_store=result_store)
    runtime = AgentLoop(
        provider=_Provider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=executor,
        policy=DefaultPolicyEngine(),
        event_store=event_store,
        options=RunOptions(workspace=tmp_path),
    )

    events = [event async for event in runtime.start("PRIVATE", model="test", instructions="safe")]
    started_index = next(
        index for index, event in enumerate(events) if event.type == EventType.TOOL_STARTED
    )
    completed_index = next(
        index for index, event in enumerate(events) if event.type == EventType.TOOL_COMPLETED
    )
    started = events[started_index]
    completed = events[completed_index]
    progress = [
        (index, event)
        for index, event in enumerate(events)
        if event.type == EventType.TOOL_PROGRESS
    ]
    envelope = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result("large-1", "eval_tool", str(completed.payload["output"])),
            events[0].run_id,
            tool.spec,
        ).content
        or "{}"
    )
    read_context = ToolExecutionContext(run_id=events[0].run_id, workspace=tmp_path)
    outside = await registry.get("tool_result_read").execute(
        {
            "ref": envelope["result_ref"],
            "offset_bytes": envelope["total_bytes"] - 32,
            "limit_bytes": 32,
        },
        read_context,
    )

    calls_before_parallel = tool.calls
    await asyncio.gather(
        executor.execute(ToolCall(call_id="parallel-1", name="eval_tool"), read_context),
        executor.execute(ToolCall(call_id="parallel-2", name="eval_tool"), read_context),
    )
    results = {
        "contract_snapshot": started.payload["contract"]["version"] == "eval-v1"
        and len(started.payload["contract"]["output_schema_sha256"]) == 64
        and "PRIVATE" not in repr(started.payload["contract"]),
        "progress_correlation": len(progress) == 2
        and all(started_index < index < completed_index for index, _ in progress)
        and all(event.payload["call_id"] == "large-1" for _, event in progress)
        and "PRIVATE" not in repr([event.payload for _, event in progress]),
        "large_result_recovery": envelope["delivery_status"] == "partial"
        and envelope["recoverable"] is True
        and envelope["next_cursor"] is not None
        and (not envelope["content"] or envelope["content"].startswith("preview-"))
        and "outside-preview" in outside["content"],
        "safe_retry_concurrency": calls_before_parallel == 2 and tool.max_active == 1,
    }

    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
