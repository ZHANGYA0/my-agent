from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, ModelStreamEvent, RunStatus
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_events
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class RecordingStreamProvider:
    name = "recording-stream"

    def __init__(self, output: str) -> None:
        self.output = output
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="unused")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        yield ModelStreamEvent.text_delta(self.output)
        yield ModelStreamEvent.completed(ModelResponse(final_text=self.output))


def build_runtime(
    store: SqlAlchemyEventStore,
    provider: RecordingStreamProvider,
    workspace: Path,
) -> AgentLoop:
    registry = ToolRegistry()
    return AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=workspace),
    )


@pytest.mark.asyncio
async def test_pending_steering_recovers_after_sqlite_reopen(tmp_path: Path) -> None:
    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'steering-recovery.db').as_posix()}"
    first_store = SqlAlchemyEventStore(database_url)
    await first_store.initialize()
    try:
        first_runtime = build_runtime(
            first_store, RecordingStreamProvider("interrupted"), tmp_path
        )
        stream = first_runtime.start("initial", model="test", instructions="safe")
        started = await anext(stream)
        while (await anext(stream)).type != EventType.MESSAGE_DELTA:
            pass
        requested = await first_runtime.steer(started.run_id, "persisted correction")
        await stream.aclose()
    finally:
        await first_store.close()

    second_store = SqlAlchemyEventStore(database_url)
    await second_store.initialize()
    recovered_provider = RecordingStreamProvider("recovered")
    try:
        recovered_runtime = build_runtime(second_store, recovered_provider, tmp_path)
        recovered = [event async for event in recovered_runtime.recover(started.run_id)]
        events = await second_store.load(started.run_id)
    finally:
        await second_store.close()

    failed_index = next(
        index for index, event in enumerate(recovered) if event.type == EventType.MODEL_FAILED
    )
    applied_index = next(
        index
        for index, event in enumerate(recovered)
        if event.type == EventType.STEERING_APPLIED
    )
    assert failed_index < applied_index
    assert recovered[applied_index].payload["request_event_ids"] == [str(requested.id)]
    assert reduce_events(events).status == RunStatus.COMPLETED
    assert recovered_provider.requests[0].items[-1].content == "persisted correction"
