from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, RunStatus
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.storage.protocol import ConcurrencyError
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class ScriptedProvider:
    name = "scripted"

    def __init__(self, responses: list[str]) -> None:
        self._responses = iter(responses)
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(final_text=next(self._responses))


def build_service(
    tmp_path: Path,
    provider: ScriptedProvider,
    *,
    history_limit: int = 20,
) -> tuple[AgentService, AgentLoop, InMemoryEventStore]:
    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(
            workspace=tmp_path,
            max_turns=3,
            conversation_history_max_messages=history_limit,
        ),
    )
    return AgentService(runtime, store), runtime, store


@pytest.mark.asyncio
async def test_follow_up_creates_a_new_run_with_durable_conversation_links(
    tmp_path: Path,
) -> None:
    provider = ScriptedProvider(["ack", "remembered"])
    service, _, _ = build_service(tmp_path, provider)

    first = await service.start("remember ORCHID", model="model-a", instructions="safe")
    conversation_id = first.state.conversation_id
    assert conversation_id == first.state.run_id

    second = await service.follow_up(
        conversation_id,
        "what did I ask?",
        model="model-b",
        instructions="safe",
    )

    assert second.state.run_id != first.state.run_id
    assert second.state.conversation_id == conversation_id
    assert second.state.parent_run_id == first.state.run_id
    assert second.state.model == "model-b"
    assert all(event.conversation_id == conversation_id for event in second.events)
    assert second.events[0].parent_run_id == first.state.run_id
    assert [(item.role, item.content) for item in provider.requests[1].items] == [
        ("user", "remember ORCHID"),
        ("assistant", "ack"),
        ("user", "what did I ask?"),
    ]

    view = await service.get_conversation(conversation_id)
    assert [run.run_id for run in view.conversation.runs] == [
        first.state.run_id,
        second.state.run_id,
    ]
    assert [message.content for message in view.conversation.messages] == [
        "remember ORCHID",
        "ack",
        "what did I ask?",
        "remembered",
    ]


@pytest.mark.asyncio
async def test_follow_up_context_uses_bounded_raw_messages_not_compaction_events(
    tmp_path: Path,
) -> None:
    provider = ScriptedProvider(["two", "three"])
    service, _, store = build_service(tmp_path, provider, history_limit=2)
    first_run_id = uuid4()
    conversation_id = first_run_id
    await store.append(
        first_run_id,
        EventType.RUN_STARTED,
        {"input": "first", "model": "test", "instructions": "safe"},
        expected_sequence=0,
        conversation_id=conversation_id,
    )
    await store.append(
        first_run_id,
        EventType.CONTEXT_COMPACTED,
        {
            "source": {
                "item_start": 0,
                "item_end_exclusive": 1,
                "contains_summary": False,
                "sha256": "0" * 64,
            },
            "replacement": {
                "kind": "message",
                "role": "user",
                "content": "SYNTHETIC-SUMMARY-MUST-NOT-CROSS-RUNS",
                "context_origin": "compacted_summary",
                "context_trust": "structure_validated_untrusted",
            },
            "trust_level": "structure_validated_untrusted",
            "nesting_depth": 1,
        },
        expected_sequence=1,
        conversation_id=conversation_id,
    )
    await store.append(
        first_run_id,
        EventType.MESSAGE_COMPLETED,
        {"role": "assistant", "content": "one"},
        expected_sequence=2,
        conversation_id=conversation_id,
    )
    await store.append(
        first_run_id,
        EventType.RUN_COMPLETED,
        {"output": "one"},
        expected_sequence=3,
        conversation_id=conversation_id,
    )
    second = await service.follow_up(conversation_id, "second", model="test", instructions="safe")

    await service.follow_up(conversation_id, "third", model="test", instructions="safe")

    items = provider.requests[1].items
    assert [(item.role, item.content) for item in items] == [
        ("user", "second"),
        ("assistant", "two"),
        ("user", "third"),
    ]
    assert "SYNTHETIC-SUMMARY" not in repr(items)
    assert second.state.status == RunStatus.COMPLETED


@pytest.mark.asyncio
async def test_follow_up_rejects_an_active_conversation(tmp_path: Path) -> None:
    provider = ScriptedProvider([])
    _, runtime, store = build_service(tmp_path, provider)
    run_id = uuid4()
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "active", "model": "test", "instructions": "safe"},
        expected_sequence=0,
        conversation_id=run_id,
    )

    with pytest.raises(ValueError, match="latest run is running"):
        await collect(runtime.follow_up(run_id, "too soon", model="test", instructions="safe"))


@pytest.mark.asyncio
async def test_store_rejects_two_follow_ups_from_the_same_parent() -> None:
    store = InMemoryEventStore()
    conversation_id = uuid4()
    parent_run_id = uuid4()
    await store.append(
        parent_run_id,
        EventType.RUN_STARTED,
        {"input": "root", "model": "test", "instructions": "safe"},
        conversation_id=conversation_id,
    )
    await store.append(
        uuid4(),
        EventType.RUN_STARTED,
        {"input": "first child", "model": "test", "instructions": "safe"},
        conversation_id=conversation_id,
        parent_run_id=parent_run_id,
    )

    with pytest.raises(ConcurrencyError, match="already has a follow-up"):
        await store.append(
            uuid4(),
            EventType.RUN_STARTED,
            {"input": "second child", "model": "test", "instructions": "safe"},
            conversation_id=conversation_id,
            parent_run_id=parent_run_id,
        )


async def collect(generator: Any) -> list[Any]:
    return [event async for event in generator]
