from __future__ import annotations

import json
from pathlib import Path

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, RunStatus
from my_agent.evals.models import ConversationEvalCase
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class RecallProvider:
    name = "deterministic-recall"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        messages = [item.content or "" for item in request.items if item.kind == "message"]
        latest = messages[-1]
        if latest.startswith("remember:"):
            return ModelResponse(final_text=f"ACK:{latest.removeprefix('remember:')}")
        remembered = [
            message.removeprefix("remember:")
            for message in messages
            if message.startswith("remember:")
        ]
        return ModelResponse(final_text=remembered[-1])


def load_cases() -> list[ConversationEvalCase]:
    path = Path(__file__).with_name("phase1_conversation_cases.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [ConversationEvalCase.model_validate(item) for item in raw]


@pytest.mark.asyncio
async def test_conversation_regression_cases_preserve_context_and_event_chain(
    tmp_path: Path,
) -> None:
    cases = load_cases()
    assert len(cases) == 3

    for case in cases:
        store = InMemoryEventStore()
        registry = ToolRegistry()
        runtime = AgentLoop(
            provider=RecallProvider(),
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=store,
            options=RunOptions(workspace=tmp_path, max_turns=3),
        )
        service = AgentService(runtime, store)
        first = await service.start(
            case.turns[0].input,
            model="deterministic-recall",
            instructions="Return deterministic output.",
        )
        conversation_id = first.state.conversation_id
        outputs = [first.state.output]
        for turn in case.turns[1:]:
            view = await service.follow_up(
                conversation_id,
                turn.input,
                model="deterministic-recall",
                instructions="Return deterministic output.",
            )
            outputs.append(view.state.output)
            conversation = await service.get_conversation(conversation_id)
            contents = [message.content for message in conversation.conversation.messages]
            assert all(required in contents for required in turn.required_prior_messages)

        conversation = await service.get_conversation(conversation_id)
        assert outputs == [turn.expected_output for turn in case.turns]
        assert all(run.status == RunStatus.COMPLETED for run in conversation.conversation.runs)
        assert len({event.run_id for event in conversation.events}) == len(case.turns)
        assert sum(event.type == EventType.RUN_STARTED for event in conversation.events) == len(
            case.turns
        )
