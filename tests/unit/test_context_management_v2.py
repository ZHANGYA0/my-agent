from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from my_agent.application.service import AgentService
from my_agent.context.budget import ContextBudget
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.calibration import TokenUsageCalibrator
from my_agent.context.evaluation import measure_context_run
from my_agent.context.protocol import ContextCompactionResult
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelInputItem,
    ModelRequest,
    ModelResponse,
    RiskLevel,
    RunBudget,
    TokenUsage,
    ToolCall,
    ToolSpec,
)
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import ToolResultChunk


class _Provider:
    name = "v2-test"

    def __init__(self, responses: list[str]) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(final_text=self.responses.pop(0))


class _Compactor:
    def __init__(self, *, fail: bool = False) -> None:
        self.inputs: list[list[ModelInputItem]] = []
        self.fail = fail

    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        self.inputs.append(items)
        if self.fail:
            raise ValueError("summary unavailable")
        return ContextCompactionResult(
            replacement=ModelInputItem.message("user", "goal and constraints retained"),
            summary={"goal": "goal and constraints retained"},
            prompt_version="v2-test",
            compactor="v2-test",
        )


class _UsageCompactor(_Compactor):
    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        result = await super().compact(items)
        return result.model_copy(update={"usage": TokenUsage(input_tokens=80, output_tokens=20)})


class _LargeReadOnlyTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="large_result",
            description="Return a large result.",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            output_schema={"type": "string"},
            risk_level=RiskLevel.R0_READ_ONLY,
        )

    async def execute(
        self, arguments: dict[str, object], context: ToolExecutionContext
    ) -> str:
        del arguments, context
        return "LOG-DETAIL-" * 500


class _VeryLargeReadOnlyTool(_LargeReadOnlyTool):
    async def execute(
        self, arguments: dict[str, object], context: ToolExecutionContext
    ) -> str:
        del arguments, context
        return "LOG-DETAIL-" * 700


class _FailingResultStore:
    async def save_text(
        self,
        run_id: UUID,
        call_id: str,
        content: str,
        *,
        media_type: str = "text/plain",
        filename: str | None = None,
    ) -> Any:
        del run_id, call_id, content, media_type, filename
        raise OSError("disk full")

    async def read_text(
        self, ref: str, *, run_id: UUID, offset_bytes: int, limit_bytes: int
    ) -> ToolResultChunk:
        del ref, run_id, offset_bytes, limit_bytes
        raise FileNotFoundError


class _ToolProvider:
    name = "tool-v2-test"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            return ModelResponse(
                tool_calls=[ToolCall(call_id="large-1", name="large_result", arguments={})],
                usage=TokenUsage(input_tokens=100),
            )
        return ModelResponse(final_text="done", usage=TokenUsage(input_tokens=120))


class _OverflowProvider:
    name = "overflow-v2-test"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            return ModelResponse(final_text="history-" * 350)
        if len(self.requests) == 2:
            raise ModelProviderError(
                "maximum context length exceeded",
                kind=ProviderErrorKind.CONTEXT_WINDOW,
                retryable=False,
                attempts=1,
            )
        return ModelResponse(final_text="recovered")


class _UsageProvider:
    name = "usage-test"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="ok", usage=TokenUsage(input_tokens=4_000))


def _runtime(
    tmp_path: Path, provider: _Provider, store: InMemoryEventStore, compactor: _Compactor
) -> AgentLoop:
    registry = ToolRegistry([])
    return AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(max_output_tokens=512),
        context_compactor=compactor,
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(
            workspace=tmp_path,
            context_management_v2=True,
            model_context_window_tokens=4_096,
            max_output_tokens_per_call=512,
        ),
    )


def test_budget_uses_exact_capacity_without_early_percentage() -> None:
    budget = ContextBudget(context_window_tokens=8_192, max_output_tokens=1_024)
    assert budget.input_capacity == 7_168
    assert budget.safety_margin == 2_048
    assert budget.input_budget == 5_120
    input_only = ContextBudget(
        context_window_tokens=8_192,
        max_output_tokens=1_024,
        max_input_tokens=6_000,
        context_window_is_input_only=True,
    )
    assert input_only.input_budget == 3_952


def test_route_calibration_increases_only_the_affected_safety_margin() -> None:
    calibrator = TokenUsageCalibrator()
    for underestimate in (150, 400, 220, 300, 700):
        calibrator.observe("route-a", estimated=1_000, actual=1_000 + underestimate)
    assert calibrator.p99_underestimate("route-a") == 700
    assert calibrator.p99_underestimate("route-b") is None
    capacity = ContextBudget(
        context_window_tokens=65_536,
        max_output_tokens=4_096,
        observed_underestimation_tokens=calibrator.p99_underestimate("route-a"),
    )
    assert capacity.safety_margin == 3_072
    larger_underestimate = capacity.__class__(
        context_window_tokens=65_536,
        max_output_tokens=4_096,
        observed_underestimation_tokens=4_000,
    )
    assert larger_underestimate.safety_margin == 4_256


@pytest.mark.asyncio
async def test_successful_model_calls_feed_runtime_budget_calibration(tmp_path: Path) -> None:
    registry = ToolRegistry([])
    runtime = AgentLoop(
        provider=_UsageProvider(),
        context_builder=DefaultContextBuilder(max_output_tokens=512),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(
            workspace=tmp_path,
            model_context_window_tokens=16_384,
            max_output_tokens_per_call=512,
        ),
    )
    for _ in range(5):
        events = [event async for event in runtime.start("tiny", model="test", instructions="safe")]
        assert events[-1].type == EventType.RUN_COMPLETED
    request = ModelRequest(model="test", instructions="safe", items=[], max_output_tokens=512)
    calibrated = runtime._v2_context_budget(request, RunBudget(), 512)
    assert calibrated.observed_underestimation_tokens is not None
    assert calibrated.observed_underestimation_tokens > 3_000
    assert calibrated.safety_margin > 3_200


@pytest.mark.asyncio
async def test_v2_summarizes_only_when_budget_requires_it(tmp_path: Path) -> None:
    provider = _Provider(["a" * 2_300, "b" * 2_300, "c" * 2_300, "done"])
    compactor = _Compactor()
    store = InMemoryEventStore()
    service = AgentService(_runtime(tmp_path, provider, store, compactor), store)

    first = await service.start("first", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    second = await service.follow_up(
        first.state.conversation_id, "second", model="test", instructions="safe"
    )
    assert not compactor.inputs
    assert second.state.status.value == "completed"
    third = await service.follow_up(
        first.state.conversation_id, "third", model="test", instructions="safe"
    )
    assert compactor.inputs
    assert any(event.type == EventType.CONVERSATION_CONTEXT_COMPACTED for event in third.events)
    assert any(item.content == "third" for item in provider.requests[-1].items)
    assert HeuristicTokenEstimator().estimate_request(provider.requests[-1]) <= 1_536
    fourth = await service.follow_up(
        first.state.conversation_id, "fourth", model="test", instructions="safe"
    )
    assert fourth.state.status.value == "completed"
    assert len(compactor.inputs) >= 2
    assert any(
        item.context_origin == "compacted_summary" for item in compactor.inputs[-1]
    )


@pytest.mark.asyncio
async def test_compaction_usage_is_persisted_and_counted(tmp_path: Path) -> None:
    provider = _Provider(["a" * 2_300, "b" * 2_300, "done"])
    compactor = _UsageCompactor()
    store = InMemoryEventStore()
    service = AgentService(_runtime(tmp_path, provider, store, compactor), store)
    first = await service.start("first", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    await service.follow_up(
        first.state.conversation_id, "second", model="test", instructions="safe"
    )
    third = await service.follow_up(
        first.state.conversation_id, "third", model="test", instructions="safe"
    )
    metrics = measure_context_run(third.events, task_succeeded=True, elapsed_seconds=1)
    assert metrics.summary_count == 1
    assert metrics.summary_model_calls == 1
    assert metrics.model_calls == 2
    assert metrics.input_tokens == 80
    assert third.state.usage.input_tokens == 80


@pytest.mark.asyncio
async def test_v2_summary_failure_reports_capacity_error(tmp_path: Path) -> None:
    provider = _Provider(["a" * 2_300, "b" * 2_300])
    compactor = _Compactor(fail=True)
    store = InMemoryEventStore()
    service = AgentService(_runtime(tmp_path, provider, store, compactor), store)

    first = await service.start("first", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    await service.follow_up(
        first.state.conversation_id, "second", model="test", instructions="safe"
    )
    third = await service.follow_up(
        first.state.conversation_id, "third", model="test", instructions="safe"
    )
    assert any(event.type == EventType.CONTEXT_COMPACTION_FAILED for event in third.events)
    assert any(event.type == EventType.RUN_BUDGET_EXHAUSTED for event in third.events)
    assert len(provider.requests) == 2


@pytest.mark.asyncio
async def test_v2_does_not_drop_oversized_current_user_request(tmp_path: Path) -> None:
    provider = _Provider([])
    compactor = _Compactor()
    store = InMemoryEventStore()
    result = await AgentService(_runtime(tmp_path, provider, store, compactor), store).start(
        "USER-REQUEST-" * 1_000, model="test", instructions="safe"
    )
    assert not provider.requests
    assert not compactor.inputs
    assert any(event.type == EventType.RUN_BUDGET_EXHAUSTED for event in result.events)
    assert result.state.items[0].content is not None
    assert "USER-REQUEST-" in result.state.items[0].content


@pytest.mark.asyncio
async def test_v2_clears_tool_result_before_summarizing(tmp_path: Path) -> None:
    provider = _ToolProvider()
    compactor = _Compactor()
    store = InMemoryEventStore()
    registry = ToolRegistry([_LargeReadOnlyTool()])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(max_output_tokens=512),
        context_compactor=compactor,
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(
            workspace=tmp_path,
            context_management_v2=True,
            model_context_window_tokens=4_096,
            max_output_tokens_per_call=512,
        ),
    )
    result = await AgentService(runtime, store).start("inspect", model="test", instructions="safe")
    assert result.state.status.value == "completed"
    assert not compactor.inputs
    assert len(provider.requests) == 2
    result_item = next(
        item for item in provider.requests[1].items if item.kind == "tool_result"
    )
    assert result_item.content is not None
    assert "old_tool_result_cleared" in result_item.content
    assert "tool-event://" in result_item.content
    saved = next(event for event in result.events if event.type == EventType.TOOL_COMPLETED)
    assert "LOG-DETAIL-" in saved.payload["output"]
    metrics = measure_context_run(
        result.events, task_succeeded=result.state.output == "done", elapsed_seconds=0.1
    )
    assert metrics.task_succeeded
    assert metrics.model_calls == 2
    assert metrics.input_tokens == 220
    assert metrics.summary_count == 0
    assert metrics.tool_result_reads == 0


@pytest.mark.asyncio
async def test_failed_result_capture_warns_without_rerunning_tool(tmp_path: Path) -> None:
    registry = ToolRegistry([_VeryLargeReadOnlyTool()])
    executor = DefaultToolExecutor(registry, result_store=_FailingResultStore())
    outcome = await executor.execute_with_artifacts(
        ToolCall(call_id="large-1", name="large_result", arguments={}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    envelope = json.loads(outcome.output)
    assert envelope["recoverable"] is False
    assert envelope["capture_error"] == "OSError"
    assert envelope["result_ref"] is None
    assert outcome.artifact_capture_error_types == ["OSError"]


@pytest.mark.asyncio
async def test_v2_context_overflow_retries_once_with_smaller_context(tmp_path: Path) -> None:
    provider = _OverflowProvider()
    compactor = _Compactor()
    store = InMemoryEventStore()
    registry = ToolRegistry([])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(max_output_tokens=512),
        context_compactor=compactor,
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(
            workspace=tmp_path,
            context_management_v2=True,
            model_context_window_tokens=4_096,
            max_output_tokens_per_call=512,
            max_turns=1,
        ),
    )
    service = AgentService(runtime, store)
    first = await service.start("first", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    second = await service.follow_up(
        first.state.conversation_id, "second", model="test", instructions="safe"
    )
    assert second.state.output == "recovered"
    assert len(provider.requests) == 3
    assert compactor.inputs
    assert any(
        event.type == EventType.TURN_COMPLETED
        and event.payload.get("outcome") == "context_retry"
        for event in second.events
    )


@pytest.mark.asyncio
async def test_explicit_v2_compaction_surfaces_failure_without_losing_history(
    tmp_path: Path,
) -> None:
    provider = _Provider(["answer"])
    compactor = _Compactor(fail=True)
    store = InMemoryEventStore()
    service = AgentService(_runtime(tmp_path, provider, store, compactor), store)
    first = await service.start("original request", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    compact_events = [event async for event in service.stream_compact(first.state.conversation_id)]
    assert any(event.type == EventType.CONTEXT_COMPACTION_FAILED for event in compact_events)
    assert compact_events[-1].type == EventType.RUN_FAILED
    conversation = await store.load_conversation(first.state.conversation_id)
    assert any(
        event.type == EventType.RUN_STARTED
        and event.payload.get("input") == "original request"
        for event in conversation
    )
