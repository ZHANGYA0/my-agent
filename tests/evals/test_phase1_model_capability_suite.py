from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.models import (
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelStreamEvent,
)
from my_agent.models.gateway import ModelGateway
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Legacy:
    name = "legacy"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="done")


class _StreamingLegacy(_Legacy):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        yield ModelStreamEvent.completed(await self.generate(request))


class _Declared(_Legacy):
    enabled = True

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(streaming=True, tool_calling=self.enabled)


@pytest.mark.asyncio
async def test_versioned_model_capability_cases(tmp_path: Path) -> None:
    case_path = Path(__file__).with_name("phase1_model_capability_cases.json")
    cases: list[dict[str, Any]] = json.loads(case_path.read_text(encoding="utf-8"))
    provider = _Declared()
    gateway = ModelGateway(provider)
    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=gateway,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
    )
    first = [event async for event in runtime.start("first", model="test", instructions="safe")]
    provider.enabled = False
    second = [
        event
        async for event in runtime.follow_up(
            first[0].run_id,
            "second",
            model="test",
            instructions="safe",
        )
    ]

    first_capabilities = reduce_run(first).model_capabilities
    second_capabilities = reduce_run(second).model_capabilities
    results = {
        "explicit_declaration": gateway.capabilities
        == ModelProviderCapabilities(streaming=True, tool_calling=False)
        and gateway.capabilities.reasoning_effort is False
        and gateway.capabilities.prompt_caching is False,
        "run_snapshot": first_capabilities
        == ModelProviderCapabilities(streaming=True, tool_calling=True)
        and second_capabilities == ModelProviderCapabilities(streaming=True)
        and first[0].payload["model_capabilities"]["tool_calling"] is True,
        "legacy_fallback": ModelGateway(_Legacy()).capabilities == ModelProviderCapabilities()
        and ModelGateway(_StreamingLegacy()).capabilities
        == ModelProviderCapabilities(streaming=True),
    }
    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
