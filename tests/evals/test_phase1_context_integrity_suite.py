from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ModelRequest, ModelResponse, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    name = "context-eval"

    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)


class _Compactor:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.inputs: list[list[ModelInputItem]] = []

    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        self.inputs.append(items)
        if self.fail:
            raise ValueError("deterministic compaction failure")
        return ContextCompactionResult(
            replacement=ModelInputItem.message("system", "historical data"),
            summary={"goal": "historical data"},
            prompt_version="context-eval-v1",
            compactor="eval",
        )


def _runtime(tmp_path: Path, provider: _Provider, compactor: _Compactor) -> AgentLoop:
    registry = ToolRegistry([EchoTool()])
    return AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        context_compactor=compactor,
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(
            workspace=tmp_path,
            context_management_v2=False,
            max_turns=5,
            compaction_threshold_tokens=1,
            compaction_keep_recent_items=2,
        ),
    )


@pytest.mark.asyncio
async def test_versioned_context_integrity_cases(tmp_path: Path) -> None:
    cases: list[dict[str, Any]] = json.loads(
        Path(__file__).with_name("phase1_context_integrity_cases.json").read_text(encoding="utf-8")
    )
    provider = _Provider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="one", name="echo", arguments={"text": "1"})]
            ),
            ModelResponse(
                tool_calls=[ToolCall(call_id="two", name="echo", arguments={"text": "2"})]
            ),
            ModelResponse(final_text="done"),
        ]
    )
    compactor = _Compactor()
    events = [
        event
        async for event in _runtime(tmp_path, provider, compactor).start(
            "original input", model="test", instructions="safe"
        )
    ]
    compacted = [event for event in events if event.type == EventType.CONTEXT_COMPACTED]

    fallback_provider = _Provider(
        [
            ModelResponse(
                tool_calls=[ToolCall(call_id="fail", name="echo", arguments={"text": "x"})]
            ),
            ModelResponse(final_text="completed with original context"),
        ]
    )
    fallback_events = [
        event
        async for event in _runtime(tmp_path, fallback_provider, _Compactor(fail=True)).start(
            "fallback input", model="test", instructions="safe"
        )
    ]

    results = {
        "authority_boundary": all(
            event.payload["replacement"]["role"] == "user"
            and event.payload["replacement"]["context_origin"] == "compacted_summary"
            and event.payload["replacement"]["context_trust"] == "structure_validated_untrusted"
            for event in compacted
        ),
        "no_nested_summary": len(compacted) == 2
        and all(
            item.context_origin == "original"
            for compaction_input in compactor.inputs
            for item in compaction_input
        )
        and all(
            event.payload["nesting_depth"] == 1
            and len(event.payload["source"]["sha256"]) == 64
            and event.payload["source"]["contains_summary"] is False
            for event in compacted
        ),
        "failure_fallback": any(
            event.type == EventType.CONTEXT_COMPACTION_FAILED for event in fallback_events
        )
        and fallback_events[-1].type == EventType.RUN_COMPLETED
        and fallback_provider.requests[-1].items[0].content == "fallback input",
    }

    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
