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
    name = "recovery"

    def __init__(self, output: str) -> None:
        self.output = output
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(final_text=self.output)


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
        options=RunOptions(workspace=workspace),
    )
    return AgentService(runtime, store)


@pytest.mark.asyncio
async def test_retry_and_undo_rebuild_after_sqlite_reopen(tmp_path: Path) -> None:
    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'retry-undo.db').as_posix()}"
    first_store = SqlAlchemyEventStore(database_url)
    await first_store.initialize()
    try:
        first = await build_service(
            first_store, RecordingProvider("original answer"), tmp_path
        ).start("original question", model="test", instructions="safe")
        conversation_id = first.state.conversation_id
        assert conversation_id is not None
        original_events = await first_store.load(first.state.run_id)
    finally:
        await first_store.close()

    retry_provider = RecordingProvider("retry answer")
    retry_store = SqlAlchemyEventStore(database_url)
    await retry_store.initialize()
    try:
        retried = await build_service(retry_store, retry_provider, tmp_path).retry(
            first.state.run_id
        )
        retry_events = await retry_store.load(retried.state.run_id)
    finally:
        await retry_store.close()

    undo_store = SqlAlchemyEventStore(database_url)
    await undo_store.initialize()
    try:
        undone = await build_service(undo_store, RecordingProvider("unused"), tmp_path).undo(
            conversation_id
        )
    finally:
        await undo_store.close()

    follow_provider = RecordingProvider("continued")
    follow_store = SqlAlchemyEventStore(database_url)
    await follow_store.initialize()
    try:
        followed = await build_service(follow_store, follow_provider, tmp_path).follow_up(
            conversation_id,
            "next question",
            model="test",
            instructions="safe",
        )
        original_after = await follow_store.load(first.state.run_id)
        retry_after = await follow_store.load(retried.state.run_id)
    finally:
        await follow_store.close()

    assert [(item.role, item.content) for item in retry_provider.requests[0].items] == [
        ("user", "original question")
    ]
    assert undone.conversation.undone_run_ids == [retried.state.run_id]
    assert [(item.role, item.content) for item in follow_provider.requests[0].items] == [
        ("user", "original question"),
        ("assistant", "original answer"),
        ("user", "next question"),
    ]
    assert followed.state.output == "continued"
    assert original_after == original_events
    assert retry_after == retry_events
