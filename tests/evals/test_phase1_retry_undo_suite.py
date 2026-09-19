from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.models import ModelRequest, ModelResponse, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_conversation
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "retry-undo-eval"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)


def _runtime(
    tmp_path: Path,
    provider: _Provider,
    *,
    with_echo: bool = False,
) -> tuple[AgentLoop, InMemoryEventStore]:
    store = InMemoryEventStore()
    registry = ToolRegistry([EchoTool()] if with_echo else [])
    return (
        AgentLoop(
            provider=provider,
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=store,
            options=RunOptions(workspace=tmp_path),
        ),
        store,
    )


@pytest.mark.asyncio
async def test_versioned_retry_undo_cases(tmp_path: Path) -> None:
    case_path = Path(__file__).with_name("phase1_retry_undo_cases.json")
    cases: list[dict[str, Any]] = json.loads(case_path.read_text(encoding="utf-8"))

    retry_provider = _Provider([ModelResponse(final_text="old"), ModelResponse(final_text="fresh")])
    retry_runtime, retry_store = _runtime(tmp_path, retry_provider)
    first = [
        event
        async for event in retry_runtime.start(
            "same", model="model-a", instructions="instruction-a"
        )
    ]
    retried = [event async for event in retry_runtime.retry(first[0].run_id)]
    retry_result = (
        retried[0].run_id != first[0].run_id
        and retried[0].parent_run_id == first[0].run_id
        and retry_provider.requests[1].model == "model-a"
        and retry_provider.requests[1].instructions == "instruction-a"
        and [(item.role, item.content) for item in retry_provider.requests[1].items]
        == [("user", "same")]
    )

    target_before = await retry_store.load(retried[0].run_id)
    _ = [event async for event in retry_runtime.undo(first[0].run_id)]
    projection = reduce_conversation(
        await retry_store.load_conversation(first[0].run_id),
        conversation_id=first[0].run_id,
    )
    undo_result = (
        await retry_store.load(retried[0].run_id) == target_before
        and projection.undone_run_ids == [retried[0].run_id]
        and len(projection.runs) == 3
        and [message.content for message in projection.messages] == ["same", "old"]
    )

    tool_provider = _Provider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="echo-eval", name="echo", arguments={"text": "x"})]
            ),
            ModelResponse(final_text="done"),
        ]
    )
    tool_runtime, tool_store = _runtime(tmp_path, tool_provider, with_echo=True)
    tool_run = [
        event async for event in tool_runtime.start("tool", model="test", instructions="safe")
    ]
    conversation_before = await tool_store.load_conversation(tool_run[0].run_id)
    rejected = 0
    for operation in (
        tool_runtime.retry(tool_run[0].run_id),
        tool_runtime.undo(tool_run[0].run_id),
    ):
        with pytest.raises(ValueError, match="tool execution"):
            _ = [event async for event in operation]
        rejected += 1
    side_effect_result = (
        rejected == 2
        and len(tool_provider.requests) == 2
        and await tool_store.load_conversation(tool_run[0].run_id) == conversation_before
    )

    results = {
        "retry_context_isolation": retry_result,
        "undo_projection": undo_result,
        "side_effect_boundary": side_effect_result,
    }
    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
