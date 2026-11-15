from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import ModelRequest, ModelResponse, ToolCall
from my_agent.models.providers.demo import DemoProvider
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_conversation, reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.storage.projecting_store import ProjectingEventStore
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore, _state_projection_columns
from my_agent.storage.state_view import RuntimeStateReader
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _NoProjection:
    async def apply(self, event: AgentEvent) -> None:
        del event

    async def rebuild(self, events: list[AgentEvent]) -> None:
        del events


class _CountingSql(SqlAlchemyEventStore):
    full_loads = 0

    async def load(self, run_id):
        self.full_loads += 1
        return await super().load(run_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["memory", "sql", "projecting"])
async def test_state_reads_preserve_scope_semantics_and_complete_audit(
    tmp_path: Path,
    mode: str,
) -> None:
    native = _CountingSql(f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}")
    if mode != "memory":
        await native.initialize()
    source = InMemoryEventStore() if mode == "memory" else native
    # Projection operations are not used here; the decorator's native read
    # delegation must avoid the full source-load fallback.
    store = ProjectingEventStore(source, _NoProjection()) if mode == "projecting" else source
    try:
        root, other, call = uuid4(), uuid4(), uuid4()
        for run in (root, other):
            await source.append(
                run,
                EventType.RUN_STARTED,
                {
                    "input": "original",
                    "model": "demo",
                    "instructions": "rules",
                },
            )
            await source.append(
                run,
                EventType.MODEL_STARTED,
                {
                    "request": {"audit_sentinel": "x" * 100_000},
                    "turn": 1,
                },
                model_call_id=call,
            )
            await source.append(
                run,
                EventType.MODEL_COMPLETED,
                {
                    "final_text": None,
                    "reasoning": "recorded text",
                    "tool_calls": [],
                },
                model_call_id=call,
            )
        reader = RuntimeStateReader(store)
        thin = await reader.load(root)
        if mode != "memory":
            assert native.full_loads == 0  # SQL omitted archives before Python decoding.
        raw = await store.load(root)
        assert reduce_run(raw).model_dump() == reduce_run(thin).model_dump()
        assert [event.id for event in thin] == [event.id for event in raw]
        assert thin[1].payload == {}
        assert raw[1].payload["request"]["audit_sentinel"] == "x" * 100_000
        assert [event.id for event in await reader.load_after(root, 1)] == [
            event.id for event in raw[1:]
        ]
        assert [event.id for event in await reader.load_conversation(root)] == [
            event.id for event in raw
        ]
        full_conversation = await store.load_conversation(root)
        lean_conversation = await reader.load_conversation(root)
        assert (
            reduce_conversation(full_conversation).model_dump()
            == reduce_conversation(lean_conversation).model_dump()
        )
        assert (await store.load(root))[1].payload["request"]["audit_sentinel"] == "x" * 100_000
    finally:
        await source.close()


class _RecordingProvider(DemoProvider):
    def __init__(self) -> None:
        self.requests: list[dict] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request.model_dump(mode="json"))
        if request.items[-1].kind == "tool_result":
            return ModelResponse(final_text="done")
        return ModelResponse(
            tool_calls=[
                ToolCall(call_id="fixed", name="echo", arguments={"text": "evidence"}),
            ]
        )


@pytest.mark.asyncio
async def test_next_provider_requests_equal_and_service_keeps_full_request_archive(
    tmp_path: Path,
) -> None:
    requests = []
    for lean in (False, True):
        source = InMemoryEventStore()
        provider = _RecordingProvider()
        registry = ToolRegistry([EchoTool()])
        loop = AgentLoop(
            provider=provider,
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=source,
            options=RunOptions(workspace=tmp_path, max_turns=5),
        )
        if not lean:
            # Controlled old full-read implementation, not a different prompt/provider.
            loop._state_reader = source
        service = AgentService(loop, source)
        view = await service.start("original", model="demo", instructions="rules")
        assert view.state.output == "done"
        starts = [event for event in view.events if event.type == EventType.MODEL_STARTED]
        assert len(starts) == 2 and all(event.payload["request"] for event in starts)
        requests.append(provider.requests)
    assert requests[0] == requests[1]


@pytest.mark.parametrize("dialect", [sqlite.dialect(), postgresql.dialect()])
def test_state_projection_is_typed_portable_sql_not_json_dialect_specific(dialect) -> None:
    compiled = select(*_state_projection_columns()).compile(dialect=dialect)
    assert "CASE WHEN" in str(compiled)
    assert "agent_events.payload END AS payload" in str(compiled)
    assert {} in compiled.params.values()
