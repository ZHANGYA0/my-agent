from __future__ import annotations

from pathlib import Path

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.models import ModelRequest, ModelResponse, RunBudget
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "budget-recovery"

    def __init__(self, output: str) -> None:
        self.output = output
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(final_text=self.output)


def _service(store: SqlAlchemyEventStore, provider: _Provider, workspace: Path) -> AgentService:
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=workspace),
    )
    return AgentService(runtime, store)


@pytest.mark.asyncio
async def test_budget_terminal_rebuilds_and_allows_follow_up_after_reopen(
    tmp_path: Path,
) -> None:
    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'budget.db').as_posix()}"
    first_provider = _Provider("unused")
    first_store = SqlAlchemyEventStore(database_url)
    await first_store.initialize()
    try:
        first = await _service(first_store, first_provider, tmp_path).start(
            "original",
            model="test",
            instructions="safe",
            budget=RunBudget(max_turns=2, max_total_tokens=1),
        )
        conversation_id = first.state.conversation_id
        assert conversation_id is not None
        first_events = await first_store.load(first.state.run_id)
    finally:
        await first_store.close()

    second_provider = _Provider("continued")
    second_store = SqlAlchemyEventStore(database_url)
    await second_store.initialize()
    try:
        rebuilt = await _service(second_store, second_provider, tmp_path).get(first.state.run_id)
        followed = await _service(second_store, second_provider, tmp_path).follow_up(
            conversation_id,
            "next",
            model="test",
            instructions="safe",
        )
        unchanged = await second_store.load(first.state.run_id)
    finally:
        await second_store.close()

    assert first_provider.requests == []
    assert rebuilt.state.status.value == "failed"
    assert rebuilt.state.budget == RunBudget(max_turns=2, max_total_tokens=1)
    assert followed.state.output == "continued"
    assert unchanged == first_events
    assert [(item.role, item.content) for item in second_provider.requests[0].items] == [
        ("user", "original"),
        ("user", "next"),
    ]
