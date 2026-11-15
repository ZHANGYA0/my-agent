from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, RunBudget
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.builtin.echo import EchoTool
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
    assert rebuilt.state.budget == first.state.budget
    assert rebuilt.state.budget is not None
    assert rebuilt.state.budget.deadline_at is not None
    assert rebuilt.state.budget.model_dump(exclude={"deadline_at"}) == RunBudget(
        max_turns=2,
        max_total_tokens=1,
    ).model_dump(exclude={"deadline_at"})
    assert followed.state.output == "continued"
    assert unchanged == first_events
    assert [(item.role, item.content) for item in second_provider.requests[0].items] == [
        ("user", "original"),
        ("user", "next"),
    ]


@pytest.mark.asyncio
async def test_expired_deadline_survives_sqlite_reopen_and_stops_before_provider(
    tmp_path: Path,
) -> None:
    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'deadline.db').as_posix()}"
    run_id = uuid4()
    first_store = SqlAlchemyEventStore(database_url)
    await first_store.initialize()
    try:
        budget = RunBudget(
            max_wall_time_seconds=10,
            deadline_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        await first_store.append(
            run_id,
            EventType.RUN_STARTED,
            {
                "input": "recover",
                "model": "test",
                "instructions": "safe",
                "provider": "budget-recovery",
                "budget": budget.model_dump(mode="json"),
            },
            expected_sequence=0,
            conversation_id=run_id,
        )
    finally:
        await first_store.close()

    provider = _Provider("must not run")
    second_store = SqlAlchemyEventStore(database_url)
    await second_store.initialize()
    try:
        recovered = await _service(second_store, provider, tmp_path).recover(run_id)
    finally:
        await second_store.close()

    assert provider.requests == []
    assert recovered.events[-1].type == EventType.RUN_BUDGET_EXHAUSTED
    assert recovered.events[-1].payload["dimension"] == "wall_time_seconds"


@pytest.mark.asyncio
async def test_saved_autonomous_policy_survives_reopen_inside_former_reserve_window(
    tmp_path: Path,
) -> None:
    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'autonomous.db').as_posix()}"
    run_id = uuid4()
    budget = RunBudget(
        max_turns=4,
        max_wall_time_seconds=300,
        terminal_synthesis_enabled=False,
        deadline_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    first_store = SqlAlchemyEventStore(database_url)
    await first_store.initialize()
    try:
        await first_store.append(
            run_id,
            EventType.RUN_STARTED,
            {
                "input": "resume research",
                "model": "test",
                "instructions": "safe",
                "provider": "budget-recovery",
                "budget": budget.model_dump(mode="json"),
            },
            expected_sequence=0,
            conversation_id=run_id,
        )
    finally:
        await first_store.close()

    provider = _Provider("Autonomous answer")
    store = SqlAlchemyEventStore(database_url)
    await store.initialize()
    try:
        registry = ToolRegistry([EchoTool()])
        runtime = AgentLoop(
            provider=provider,
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=store,
            options=RunOptions(workspace=tmp_path, terminal_synthesis_enabled=True),
        )
        recovered = await AgentService(runtime, store).recover(run_id)
        assert recovered.state.output == "Autonomous answer"
        assert recovered.state.budget == budget
        assert provider.requests[0].tools and provider.requests[0].tool_choice == "auto"
        assert not any(
            event.payload.get("outcome") == "terminal_reserve" for event in recovered.events
        )
    finally:
        await store.close()
