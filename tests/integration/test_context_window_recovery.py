from __future__ import annotations

from pathlib import Path

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ModelRequest, ModelResponse
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.invariants import validate_conversation_events
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "recovery-context"

    def __init__(self, responses: list[str]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(final_text=self.responses.pop(0))


class _Compactor:
    def __init__(self, marker: str) -> None:
        self.marker = marker
        self.inputs: list[list[ModelInputItem]] = []

    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        self.inputs.append(items)
        return ContextCompactionResult(
            replacement=ModelInputItem.message("system", self.marker),
            summary={"goal": self.marker},
            prompt_version="recovery-v1",
            compactor="recovery",
        )


async def _build(
    database_url: str,
    workspace: Path,
    provider: _Provider,
    compactor: _Compactor,
    *,
    v2: bool = False,
) -> tuple[AgentService, SqlAlchemyEventStore]:
    store = SqlAlchemyEventStore(database_url)
    await store.initialize()
    registry = ToolRegistry([])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(max_output_tokens=512 if v2 else None),
        context_compactor=compactor,
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(
            workspace=workspace,
            conversation_history_max_messages=2,
            conversation_summary_segment_messages=2,
            conversation_summary_max_segments=2,
            context_management_v2=v2,
            model_context_window_tokens=4_096 if v2 else 16_384,
            max_output_tokens_per_call=512 if v2 else None,
        ),
    )
    return AgentService(runtime, store), store


@pytest.mark.asyncio
async def test_segment_summaries_rebuild_across_sqlite_reopen(tmp_path: Path) -> None:
    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'context.db').as_posix()}"
    first_compactor = _Compactor("persisted-1")
    first_service, first_store = await _build(
        database_url,
        tmp_path,
        _Provider(["answer-1", "answer-2"]),
        first_compactor,
    )
    first = await first_service.start("question-1", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    await first_service.follow_up(
        first.state.conversation_id,
        "question-2",
        model="test",
        instructions="safe",
    )
    await first_store.close()

    second_provider = _Provider(["answer-3"])
    second_service, second_store = await _build(
        database_url, tmp_path, second_provider, first_compactor
    )
    third = await second_service.follow_up(
        first.state.conversation_id,
        "question-3",
        model="test",
        instructions="safe",
    )
    assert len(first_compactor.inputs) == 1
    assert any(event.type == EventType.CONVERSATION_CONTEXT_COMPACTED for event in third.events)
    await second_store.close()

    second_compactor = _Compactor("persisted-2")
    third_provider = _Provider(["answer-4"])
    third_service, third_store = await _build(
        database_url, tmp_path, third_provider, second_compactor
    )
    fourth = await third_service.follow_up(
        first.state.conversation_id,
        "question-4",
        model="test",
        instructions="safe",
    )
    conversation_events = await third_store.load_conversation(first.state.conversation_id)

    assert [[item.content for item in items] for items in second_compactor.inputs] == [
        ["question-2", "answer-2"]
    ]
    assert [item.content for item in third_provider.requests[0].items] == [
        "persisted-1",
        "persisted-2",
        "question-3",
        "answer-3",
        "question-4",
    ]
    assert validate_conversation_events(conversation_events) == conversation_events
    assert fourth.events[-1].type == EventType.RUN_COMPLETED
    await third_store.close()


@pytest.mark.asyncio
async def test_v2_rolling_summary_survives_sqlite_reopen(tmp_path: Path) -> None:
    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'context-v2.db').as_posix()}"
    first_compactor = _Compactor("summary-v2-1")
    first_service, first_store = await _build(
        database_url,
        tmp_path,
        _Provider(["a" * 2_300, "b" * 2_300]),
        first_compactor,
        v2=True,
    )
    first = await first_service.start("first", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    await first_service.follow_up(
        first.state.conversation_id, "second", model="test", instructions="safe"
    )
    assert not first_compactor.inputs
    await first_store.close()

    second_compactor = _Compactor("summary-v2-2")
    second_service, second_store = await _build(
        database_url,
        tmp_path,
        _Provider(["c" * 2_300]),
        second_compactor,
        v2=True,
    )
    third = await second_service.follow_up(
        first.state.conversation_id, "third", model="test", instructions="safe"
    )
    assert any(event.type == EventType.CONVERSATION_CONTEXT_COMPACTED for event in third.events)
    await second_store.close()

    third_compactor = _Compactor("summary-v2-3")
    third_provider = _Provider(["done"])
    third_service, third_store = await _build(
        database_url, tmp_path, third_provider, third_compactor, v2=True
    )
    fourth = await third_service.follow_up(
        first.state.conversation_id, "fourth", model="test", instructions="safe"
    )
    assert fourth.state.status.value == "completed"
    assert any(
        item.context_origin == "compacted_summary" for item in third_provider.requests[0].items
    )
    assert any(item.context_origin == "compacted_summary" for item in third_compactor.inputs[0])
    assert validate_conversation_events(
        await third_store.load_conversation(first.state.conversation_id)
    )
    await third_store.close()
