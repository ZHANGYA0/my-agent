from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ConversationMessage,
    ModelInputItem,
    ModelRequest,
    ModelResponse,
    RunStatus,
    ToolCall,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import (
    AgentLoop,
    RunOptions,
    _drop_oldest_prior_history_prefix,
    _flatten_history_items,
    _group_items_by_conversation_messages,
)
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.storage.protocol import ConcurrencyError
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import AgentTool
from my_agent.tools.registry import ToolRegistry


class ScriptedProvider:
    name = "scripted"

    def __init__(self, responses: list[str]) -> None:
        self._responses = iter(responses)
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(final_text=next(self._responses))


class ToolScriptedProvider:
    name = "scripted"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)


def build_service(
    tmp_path: Path,
    provider: ScriptedProvider | ToolScriptedProvider,
    *,
    history_limit: int = 20,
    tools: list[AgentTool] | None = None,
    max_turns: int = 3,
) -> tuple[AgentService, AgentLoop, InMemoryEventStore]:
    store = InMemoryEventStore()
    registry = ToolRegistry(tools or [])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(
            workspace=tmp_path,
            context_management_v2=False,
            max_turns=max_turns,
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


@pytest.mark.asyncio
async def test_follow_up_includes_prior_tool_calls_and_results(tmp_path: Path) -> None:
    provider = ToolScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(call_id="pwd-1", name="echo", arguments={"text": "D:/my-agent"})
                ]
            ),
            ModelResponse(final_text="D:/my-agent"),
            ModelResponse(final_text="I ran echo"),
        ]
    )
    service, _, store = build_service(tmp_path, provider, tools=[EchoTool()])

    first = await service.start("run pwd", model="test", instructions="safe")
    conversation_id = first.state.conversation_id
    assert conversation_id is not None
    second = await service.follow_up(
        conversation_id,
        "which tools did you execute?",
        model="test",
        instructions="safe",
    )

    follow_up_items = provider.requests[-1].items
    assert [item.kind for item in follow_up_items] == [
        "message",
        "tool_call",
        "tool_result",
        "message",
        "message",
    ]
    assert follow_up_items[1].name == "echo"
    assert follow_up_items[1].call_id == "pwd-1"
    assert follow_up_items[1].arguments == {"text": "D:/my-agent"}
    assert follow_up_items[2].call_id == "pwd-1"
    assert follow_up_items[2].content == "D:/my-agent"
    assert follow_up_items[-1].content == "which tools did you execute?"
    conversation_events = await store.load_conversation(conversation_id)
    assert [event.type for event in conversation_events].count(EventType.TOOL_COMPLETED) == 1
    assert second.state.status == RunStatus.COMPLETED


def test_group_items_keeps_tools_with_the_following_assistant_message() -> None:
    run_id = uuid4()
    occurred_at = datetime.now(UTC)
    user = ConversationMessage(
        event_id=uuid4(),
        run_id=run_id,
        role="user",
        content="run pwd",
        occurred_at=occurred_at,
    )
    assistant = ConversationMessage(
        event_id=uuid4(),
        run_id=run_id,
        role="assistant",
        content="done",
        occurred_at=occurred_at,
    )
    items = [
        ModelInputItem.message("user", "run pwd"),
        ModelInputItem.reasoning("need the workspace path"),
        ModelInputItem.tool_call(
            ToolCall(call_id="pwd-1", name="command", arguments={"cmd": "pwd"})
        ),
        ModelInputItem.tool_result("pwd-1", "command", "/repo"),
        ModelInputItem.message("assistant", "done"),
    ]

    grouped = _group_items_by_conversation_messages(items, [user, assistant])

    assert [item.kind for item in grouped[0][1]] == ["message"]
    assert [item.kind for item in grouped[1][1]] == [
        "reasoning",
        "tool_call",
        "tool_result",
        "message",
    ]


def test_compacted_history_keeps_summary_pointer_without_recreating_removed_messages() -> None:
    run_id, now = uuid4(), datetime.now(UTC)
    messages = [
        ConversationMessage(
            event_id=uuid4(), run_id=run_id, role=role, content=text, occurred_at=now
        )
        for role, text in [
            ("user", "goal"),
            ("assistant", "OLD ANSWER"),
            ("user", "OLD CORRECTION"),
            ("assistant", "OLD DETAILS"),
            ("user", "latest correction"),
            ("assistant", "done"),
        ]
    ]
    ref = f"context-recovery://{run_id}/{uuid4()}"
    summary = ModelInputItem.message("user", "summary of earlier work").model_copy(
        update={
            "context_origin": "compacted_summary",
            "context_trust": "structure_validated_untrusted",
            "context_recovery_ref": ref,
        }
    )
    call = ToolCall(call_id="recent", name="echo", arguments={"text": "recent"})
    items = [
        ModelInputItem.message("user", "goal"),
        summary,
        ModelInputItem.message("user", "latest correction"),
        ModelInputItem.tool_call(call),
        ModelInputItem.tool_result("recent", "echo", "recent"),
        ModelInputItem.message("assistant", "done"),
    ]
    groups = _group_items_by_conversation_messages(items, messages, preserve_compaction=True)
    assert groups[2][1] == groups[3][1] == []
    rebuilt = _flatten_history_items({m.event_id: group for m, group in groups}, messages)
    assert rebuilt == items
    assert [i.context_recovery_ref for i in rebuilt if i.context_recovery_ref] == [ref]


@pytest.mark.asyncio
async def test_follow_up_keeps_intermediate_text_even_when_equal_to_final(tmp_path: Path) -> None:
    provider = ToolScriptedProvider(
        [
            ModelResponse(
                final_text="same text",
                tool_calls=[
                    ToolCall(
                        call_id="read-1",
                        name="echo",
                        arguments={"text": "source"},
                    )
                ],
            ),
            ModelResponse(final_text="same text"),
            ModelResponse(final_text="follow-up"),
        ]
    )
    service, _, _ = build_service(tmp_path, provider, tools=[EchoTool()])
    first = await service.start("lookup", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    await service.follow_up(
        first.state.conversation_id,
        "continue",
        model="test",
        instructions="safe",
    )
    items = provider.requests[-1].items
    assert [item.kind for item in items] == [
        "message",
        "message",
        "tool_call",
        "tool_result",
        "message",
        "message",
    ]
    assert items[1].content == items[4].content == "same text"
    assert items[1].phase == "commentary"
    assert items[4].phase is None
    grouped = _drop_oldest_prior_history_prefix(_drop_oldest_prior_history_prefix(items))
    assert len(grouped) == 1
    assert grouped[0].content == "continue"


def test_drop_oldest_prior_history_keeps_tool_pairs_intact() -> None:
    items = [
        ModelInputItem.message("user", "run pwd"),
        ModelInputItem.tool_call(ToolCall(call_id="pwd-1", name="command", arguments={})),
        ModelInputItem.tool_result("pwd-1", "command", "/repo"),
        ModelInputItem.message("assistant", "done"),
        ModelInputItem.message("user", "what tools ran?"),
    ]

    after_user = _drop_oldest_prior_history_prefix(items)
    assert [item.kind for item in after_user] == [
        "tool_call",
        "tool_result",
        "message",
        "message",
    ]
    after_tools = _drop_oldest_prior_history_prefix(after_user)
    assert [item.kind for item in after_tools] == ["message"]
    assert after_tools[0].content == "what tools ran?"


async def collect(generator: Any) -> list[Any]:
    return [event async for event in generator]
