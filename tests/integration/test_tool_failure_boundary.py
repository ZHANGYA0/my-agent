"""Public tool failures are replayable, useful, and free of raw exception content."""

from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, RiskLevel, ToolCall, ToolSpec
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.failures import PublicToolError, ToolFailureCode
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class _FailureTool:
    spec = ToolSpec(
        name="failure_probe",
        description="Neutral failure fixture.",
        input_schema={"type": "object"},
        risk_level=RiskLevel.R0_READ_ONLY,
    )

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        raise self.error


class _Provider:
    name = "scripted-failure-boundary"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            return ModelResponse(tool_calls=[ToolCall(call_id="probe", name="failure_probe")])
        return ModelResponse(final_text="failure handled")


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [True, False])
async def test_failure_event_replay_and_next_request_share_only_safe_diagnostics(
    tmp_path: Path,
    known: bool,
) -> None:
    secret = "TEST-REMOTE-SECRET-MUST-NOT-ENTER-CONTEXT"
    error = (
        PublicToolError(ToolFailureCode.EXTRACTION_UNAVAILABLE) if known else RuntimeError(secret)
    )
    provider = _Provider()
    store = InMemoryEventStore()
    registry = ToolRegistry([_FailureTool(error)])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_turns=3),
    )
    events = [event async for event in runtime.start("test", model="fixture", instructions="test")]
    failed = next(event for event in events if event.type == EventType.TOOL_FAILED)
    assert secret not in str(failed.payload)
    replayed = reduce_run(await store.load(events[0].run_id))
    result = next(item for item in replayed.items if item.kind == "tool_result")
    assert result.is_error
    assert result.content == failed.payload["output"]
    assert any(item.content == result.content for item in provider.requests[1].items)
    if known:
        assert "extraction_unavailable" in (result.content or "")
        assert "web_fetch/web_download" in (result.content or "")
