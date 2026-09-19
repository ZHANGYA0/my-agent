from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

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
from my_agent.runtime.reducer import reduce_conversation, reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _LegacyProvider:
    name = "legacy"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="done")


class _StreamingProvider(_LegacyProvider):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        yield ModelStreamEvent.completed(await self.generate(request))


class _MutableCapabilityProvider(_LegacyProvider):
    def __init__(self) -> None:
        self.tool_calling = True

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(streaming=True, tool_calling=self.tool_calling)


def test_gateway_uses_explicit_capabilities_and_conservative_legacy_fallback() -> None:
    assert ModelGateway(_LegacyProvider()).capabilities == ModelProviderCapabilities()
    assert ModelGateway(_StreamingProvider()).capabilities == ModelProviderCapabilities(
        streaming=True
    )
    assert ModelGateway(_MutableCapabilityProvider()).capabilities == ModelProviderCapabilities(
        streaming=True, tool_calling=True
    )


@pytest.mark.asyncio
async def test_each_run_snapshots_current_capabilities_without_rewriting_history(
    tmp_path: Path,
) -> None:
    provider = _MutableCapabilityProvider()
    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
    )
    first = [event async for event in runtime.start("first", model="a", instructions="safe")]
    provider.tool_calling = False
    second = [
        event
        async for event in runtime.follow_up(
            first[0].run_id,
            "second",
            model="b",
            instructions="safe",
        )
    ]

    first_state = reduce_run(first)
    second_state = reduce_run(second)
    projection = reduce_conversation(
        await store.load_conversation(first[0].run_id),
        conversation_id=first[0].run_id,
    )
    assert first_state.model_capabilities == ModelProviderCapabilities(
        streaming=True, tool_calling=True
    )
    assert second_state.model_capabilities == ModelProviderCapabilities(streaming=True)
    assert projection.runs[0].model_capabilities == first_state.model_capabilities
    assert projection.runs[1].model_capabilities == second_state.model_capabilities
    assert first[0].payload["model_capabilities"]["tool_calling"] is True
