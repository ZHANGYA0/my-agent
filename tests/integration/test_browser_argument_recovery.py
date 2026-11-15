"""Invalid browser parameters are recoverable errors, not denied permissions."""

from pathlib import Path

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ApprovalDecision,
    ModelRequest,
    ModelResponse,
    RunStatus,
    ToolCall,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import BrowserInteractionResult, BrowserInteractionStep
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class CorrectionProvider:
    name = "scripted-browser-correction"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if len(self.requests) == 3:
            return ModelResponse(final_text="completed after approval")
        field, duration = ("time_seconds", 3) if len(self.requests) == 1 else ("wait_ms", 3000)
        return ModelResponse(
            tool_calls=[
                ToolCall(
                    call_id=f"browser-step-{len(self.requests)}",
                    name="browser_interact",
                    arguments={
                        "url": "https://example.org/demo",
                        "steps": [{"action": "wait", field: duration}],
                    },
                )
            ]
        )


class RecordingBrowser:
    def __init__(self) -> None:
        self.calls = 0

    async def interact(
        self,
        url: str,
        steps: list[BrowserInteractionStep],
        *,
        timeout_seconds: float,
        max_bytes: int,
        context: ToolExecutionContext,
    ) -> BrowserInteractionResult:
        self.calls += 1
        assert steps[0].wait_ms == 3000
        return BrowserInteractionResult(url=url, title="neutral fixture", html="<p>ok</p>")


@pytest.mark.asyncio
async def test_invalid_wait_recovers_then_still_requires_approval(tmp_path: Path) -> None:
    provider = CorrectionProvider()
    browser = RecordingBrowser()
    registry = ToolRegistry([BrowserInteractTool(browser)])
    store = InMemoryEventStore()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_turns=5),
    )
    initial = [
        event
        async for event in runtime.start(
            "wait briefly",
            model="fixture",
            instructions="use the tool",
        )
    ]
    state = reduce_run(await store.load(initial[0].run_id))
    assert state.status == RunStatus.PAUSED
    assert browser.calls == 0
    failed = [event for event in initial if event.type == EventType.TOOL_FAILED]
    assert len(failed) == 1
    assert failed[0].payload["error_code"] == "invalid_arguments"
    assert "wait_ms in milliseconds" in failed[0].payload["output"]
    assert not any(event.type == EventType.TOOL_DENIED for event in initial)
    previews = [event for event in initial if event.type == EventType.TOOL_ACTION_PREVIEWED]
    assert len(previews) == 1
    assert previews[0].payload["call"]["call_id"] == "browser-step-2"
    error_items = [item for item in provider.requests[1].items if item.kind == "tool_result"]
    assert any("wait_ms in milliseconds" in (item.content or "") for item in error_items)
    assert state.pending_action_preview is not None
    resumed = [
        event
        async for event in runtime.resume(
            state.run_id,
            ApprovalDecision.APPROVE,
            action_digest=state.pending_action_preview.action_digest,
        )
    ]
    final = reduce_run(await store.load(state.run_id))
    assert final.status == RunStatus.COMPLETED
    assert browser.calls == 1
    assert any(event.type == EventType.TOOL_COMPLETED for event in resumed)
