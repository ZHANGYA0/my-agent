"""Recovery attempts persist in the unified event DB, not in model context."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, RiskLevel, ToolCall, ToolSpec
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import BrowserInteractionResult
from my_agent.tools.failures import PublicMediaToolError, ToolFailureCode
from my_agent.tools.registry import ToolRegistry


class _ReadOnlyFixture(BrowserInteractTool):
    @property
    def spec(self) -> ToolSpec:
        spec = super().spec
        return spec.model_copy(
            update={
                "risk_level": RiskLevel.R0_READ_ONLY,
                "resource_scopes": [
                    scope for scope in spec.resource_scopes if scope != "secret:reference"
                ],
            }
        )


class _Provider:
    name = "scripted"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="frame",
                        name="browser_interact",
                        arguments={
                            "url": "https://www.youtube.com/watch?v=other",
                            "steps": [
                                {"action": "seek", "selector": "video", "time_seconds": 17.25},
                            ],
                        },
                    )
                ]
            )
        return ModelResponse(final_text="done")


@pytest.mark.asyncio
async def test_recovered_failure_is_durable_and_not_injected_into_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    async def once(
        self: object,
        url: str,
        steps: object,
        **kwargs: Any,
    ) -> BrowserInteractionResult:
        calls.append(url)
        if len(calls) == 1:
            raise PublicMediaToolError(
                ToolFailureCode.MEDIA_SEEK_TIMEOUT, {"ready_state": 1, "buffered_ranges": [[0, 2]]}
            )
        return BrowserInteractionResult(url=url, title="fixture", html="")

    monkeypatch.setattr(SandboxedChromiumInteraction, "_interact_once", once)
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}")
    await store.initialize()
    provider = _Provider()
    tool = _ReadOnlyFixture(SandboxedChromiumInteraction(LocalProcessSandbox(tmp_path), "x", "y"))
    registry = ToolRegistry([tool])
    loop = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_turns=3),
    )
    events = [event async for event in loop.start("test", model="fixture", instructions="test")]
    loaded = await store.load(events[0].run_id)
    diagnostics = [
        event
        for event in loaded
        if event.type == EventType.TOOL_PROGRESS and event.payload["progress"].get("diagnostics")
    ]
    assert len(calls) == 2
    assert all(event.payload["call_id"] == "frame" for event in diagnostics)
    assert [event.payload["progress"]["diagnostics"]["outcome"] for event in diagnostics] == [
        "started",
        "failed",
        "started",
        "started",
        "completed",
    ]
    assert any(event.type == EventType.TOOL_COMPLETED for event in loaded)
    assert not any(event.type == EventType.TOOL_FAILED for event in loaded)
    assert "MEDIA_SEEK_TIMEOUT" not in str(provider.requests[-1].items)
    await store.engine.dispose()
