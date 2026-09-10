from __future__ import annotations

from pathlib import Path

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.models import ModelRequest, ModelResponse
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class RecordingProvider:
    name = "recording"

    def __init__(self, response: str) -> None:
        self._response = response
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(final_text=self._response)


def build_service(
    store: SqlAlchemyEventStore,
    provider: RecordingProvider,
    workspace: Path,
) -> AgentService:
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=workspace, max_turns=3),
    )
    return AgentService(runtime, store)


@pytest.mark.asyncio
async def test_follow_up_recovers_prior_messages_after_store_reopen(tmp_path: Path) -> None:
    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'conversation.db').as_posix()}"
    first_store = SqlAlchemyEventStore(database_url)
    await first_store.initialize()
    try:
        first = await build_service(
            first_store, RecordingProvider("ack"), tmp_path
        ).start("remember ORCHID", model="test", instructions="safe")
        conversation_id = first.state.conversation_id
        assert conversation_id is not None
    finally:
        await first_store.close()

    second_provider = RecordingProvider("ORCHID")
    second_store = SqlAlchemyEventStore(database_url)
    await second_store.initialize()
    try:
        second = await build_service(second_store, second_provider, tmp_path).follow_up(
            conversation_id,
            "recall",
            model="test",
            instructions="safe",
        )
    finally:
        await second_store.close()

    assert second.state.output == "ORCHID"
    assert [(item.role, item.content) for item in second_provider.requests[0].items] == [
        ("user", "remember ORCHID"),
        ("assistant", "ack"),
        ("user", "recall"),
    ]
