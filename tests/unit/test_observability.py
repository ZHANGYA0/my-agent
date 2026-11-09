from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from my_agent.artifacts.local import LocalArtifactStore
from my_agent.artifacts.service import ArtifactService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.events import CURRENT_EVENT_SCHEMA_VERSION, EventType
from my_agent.domain.models import (
    ApprovalDecision,
    ModelInputItem,
    ModelPricing,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelRoute,
    ModelStreamEvent,
    RiskLevel,
    RunBudget,
    TokenUsage,
    ToolCall,
    ToolSpec,
)
from my_agent.models.routing import RouteCandidate, RoutedModelProvider
from my_agent.observability.opentelemetry import OpenTelemetryObservability
from my_agent.observability.semantics import (
    APPROVAL_ID,
    ARTIFACT_BYTES,
    ARTIFACT_ID,
    ARTIFACT_READ_SPAN,
    BUDGET_DIMENSION,
    BUDGET_LIMIT,
    BUDGET_OBSERVED,
    CONTEXT_DROPPED_ITEMS,
    CONTEXT_NESTING_DEPTH,
    CONTEXT_PRIOR_AVAILABLE,
    CONTEXT_PRIOR_SELECTED,
    CONTEXT_SCOPE,
    CONTEXT_SOURCE_ITEMS,
    CONTEXT_SPAN,
    CONTEXT_TOKENS_AFTER,
    CONTEXT_TOKENS_BEFORE,
    CONTEXT_TRUST_LEVEL,
    CONTEXT_WINDOW_SPAN,
    CONVERSATION_ID,
    ERROR_TYPE,
    ESTIMATED_COST_USD,
    EVENT_SCHEMA_VERSION,
    MODEL_CALL_ID,
    MODEL_CAPABILITY_PROMPT_CACHING,
    MODEL_CAPABILITY_REASONING_EFFORT,
    MODEL_CAPABILITY_STREAMING,
    MODEL_CAPABILITY_TOOL_CALLING,
    MODEL_FALLBACK_COUNT,
    MODEL_ROUTE_CATALOG_VERSION,
    MODEL_ROUTE_ID,
    MODEL_ROUTE_PROVIDER,
    MODEL_SPAN,
    REASONING_EFFORT,
    RETRY_SOURCE_RUN_ID,
    RUN_ID,
    RUN_SPAN,
    RUN_STATUS,
    STEERING_APPLIED_COUNT,
    STEERING_REQUEST_ID,
    STEERING_SPAN,
    TOOL_CALL_ID,
    TOOL_CONTRACT_VERSION,
    TOOL_MAX_RESULT_BYTES,
    TOOL_RISK_LEVEL,
    TOOL_SIDE_EFFECT_TYPE,
    TOOL_SPAN,
    TURN_ID,
    TURN_SPAN,
    UNDO_SPAN,
    UNDO_TARGET_RUN_ID,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class ScriptedProvider:
    name = "scripted"

    def __init__(self) -> None:
        self._responses = [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="call-1",
                        name="echo",
                        arguments={"text": "TOOL-PRIVATE-CONTENT"},
                    )
                ]
            ),
            ModelResponse(final_text="done"),
        ]

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return self._responses.pop(0)


class ApprovalProvider:
    name = "scripted"

    def __init__(self) -> None:
        self._responses = [
            ModelResponse(
                tool_calls=[ToolCall(call_id="approve-1", name="approval", arguments={})]
            ),
            ModelResponse(final_text="done"),
        ]

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return self._responses.pop(0)


class ApprovalTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="approval",
            description="Test approval trace.",
            input_schema={"type": "object", "additionalProperties": False},
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments, context
        return "approved"


class CancelStreamingProvider:
    name = "streaming"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="unused")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        yield ModelStreamEvent.text_delta("PRIVATE-DELTA")
        yield ModelStreamEvent.text_delta("must-not-persist")
        yield ModelStreamEvent.completed(ModelResponse(final_text="unused"))


class PlainProvider:
    name = "plain"

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(streaming=True, tool_calling=True)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="PRIVATE-ANSWER")


class ReasoningCostProvider:
    name = "reasoning-cost"

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(reasoning_effort=True)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        assert request.reasoning_effort == "low"
        return ModelResponse(
            final_text="PRIVATE-COST-ANSWER",
            usage=TokenUsage(input_tokens=2, output_tokens=3),
        )


class TraceCompactor:
    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        assert items
        return ContextCompactionResult(
            replacement=ModelInputItem.message("user", "PRIVATE-SUMMARY"),
            summary={"goal": "PRIVATE-SUMMARY"},
            prompt_version="trace-v1",
            compactor="trace",
        )


def build_observability() -> tuple[
    OpenTelemetryObservability, InMemorySpanExporter, TracerProvider
]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("my-agent-test")
    return OpenTelemetryObservability(tracer), exporter, provider


@pytest.mark.asyncio
async def test_runtime_emits_minimal_correlated_spans_without_content(tmp_path: Path) -> None:
    observability, exporter, tracer_provider = build_observability()
    provider = ScriptedProvider()
    registry = ToolRegistry([EchoTool()])
    store = InMemoryEventStore()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_turns=5),
        observability=observability,
    )

    emitted = [
        event
        async for event in runtime.start(
            "TOP-SECRET user input", model="test-model", instructions="private instructions"
        )
    ]
    tracer_provider.force_flush()
    spans = list(exporter.get_finished_spans())

    names = [span.name for span in spans]
    assert names.count(RUN_SPAN) == 1
    assert names.count(TURN_SPAN) == 2
    assert names.count(MODEL_SPAN) == 2
    assert names.count(TOOL_SPAN) == 1

    run_span = next(span for span in spans if span.name == RUN_SPAN)
    assert (run_span.attributes
            and run_span.attributes[EVENT_SCHEMA_VERSION] == CURRENT_EVENT_SCHEMA_VERSION)
    child_spans = [span for span in spans if span.name != RUN_SPAN]
    assert all(span.context.trace_id == run_span.context.trace_id for span in child_spans)
    turn_spans = [span for span in spans if span.name == TURN_SPAN]
    assert all(
        span.parent and span.parent.span_id == run_span.context.span_id for span in turn_spans
    )
    turn_span_ids = {span.context.span_id for span in turn_spans}
    assert all(
        span.parent and span.parent.span_id in turn_span_ids
        for span in spans
        if span.name == MODEL_SPAN
    )
    window_spans = [span for span in child_spans if span.name == CONTEXT_WINDOW_SPAN]
    assert len(window_spans) == 2
    assert all(
        span.attributes
        and span.attributes[CONTEXT_PRIOR_AVAILABLE] == 0
        and span.attributes[CONTEXT_PRIOR_SELECTED] == 0
        and span.attributes[CONTEXT_DROPPED_ITEMS] == 0
        for span in window_spans
    )

    run_id = str(emitted[0].run_id)
    turn_ids = {
        event.payload["turn_id"] for event in emitted if event.type == EventType.TURN_STARTED
    }
    assert run_span.attributes and run_span.attributes[RUN_ID] == run_id
    assert run_span.attributes[CONVERSATION_ID] == run_id
    assert {
        span.attributes[TURN_ID]
        for span in child_spans
        if span.name == MODEL_SPAN and span.attributes
    } == turn_ids
    model_call_ids = {
        str(event.model_call_id) for event in emitted if event.type == EventType.MODEL_STARTED
    }
    assert {
        span.attributes[MODEL_CALL_ID]
        for span in child_spans
        if span.name == MODEL_SPAN and span.attributes
    } == model_call_ids
    tool_span = next(span for span in spans if span.name == TOOL_SPAN)
    assert tool_span.attributes and tool_span.attributes[TOOL_CALL_ID] == "call-1"
    assert tool_span.attributes[TOOL_CONTRACT_VERSION] == "1"
    assert tool_span.attributes[TOOL_RISK_LEVEL] == "r0_read_only"
    assert tool_span.attributes[TOOL_SIDE_EFFECT_TYPE] == "none"
    assert tool_span.attributes[TOOL_MAX_RESULT_BYTES] == 65_536

    exported = repr([dict(span.attributes or {}) for span in spans])
    assert "TOP-SECRET" not in exported
    assert "private instructions" not in exported
    assert "TOOL-PRIVATE-CONTENT" not in exported
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_resume_run_span_carries_approval_id_without_approval_content(
    tmp_path: Path,
) -> None:
    observability, exporter, tracer_provider = build_observability()
    registry = ToolRegistry([ApprovalTool()])
    store = InMemoryEventStore()
    runtime = AgentLoop(
        provider=ApprovalProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
        observability=observability,
    )
    first = [
        event async for event in runtime.start("private", model="test", instructions="private")
    ]
    approval_id = next(
        event.approval_id for event in first if event.type == EventType.TOOL_APPROVAL_REQUIRED
    )
    assert approval_id is not None

    state = reduce_run(first)
    assert state.pending_action_preview is not None
    _ = [
        event
        async for event in runtime.resume(
            first[0].run_id,
            ApprovalDecision.APPROVE,
            action_digest=state.pending_action_preview.action_digest,
        )
    ]
    tracer_provider.force_flush()
    resume_span = next(
        span
        for span in exporter.get_finished_spans()
        if span.name == RUN_SPAN
        and span.attributes
        and span.attributes.get(APPROVAL_ID) == str(approval_id)
    )
    assert resume_span.attributes and set(resume_span.attributes.values()).isdisjoint(
        {"private", "approved"}
    )
    tracer_provider.shutdown()


def test_adapter_drops_unknown_content_and_does_not_export_error_message() -> None:
    observability, exporter, tracer_provider = build_observability()

    with observability.start_span(
        RUN_SPAN,
        {RUN_ID: "run-1", "agent.prompt": "TOP-SECRET", "secret": "credential"},
    ) as span:
        span.set_error("ValueError")

    tracer_provider.force_flush()
    finished = exporter.get_finished_spans()[0]
    attributes: dict[str, Any] = dict(finished.attributes or {})

    assert attributes == {RUN_ID: "run-1", ERROR_TYPE: "ValueError"}
    assert not finished.events
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_cancelled_run_span_records_status_without_delta_content(tmp_path: Path) -> None:
    observability, exporter, tracer_provider = build_observability()
    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=CancelStreamingProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
        observability=observability,
    )
    stream = runtime.start("private", model="test", instructions="private")
    started = await anext(stream)
    await anext(stream)
    await anext(stream)
    await anext(stream)
    await runtime.cancel(started.run_id)
    _ = [event async for event in stream]
    tracer_provider.force_flush()

    run_span = next(span for span in exporter.get_finished_spans() if span.name == RUN_SPAN)
    assert run_span.attributes and run_span.attributes[RUN_STATUS] == "cancelled"
    assert "PRIVATE-DELTA" not in repr(dict(run_span.attributes))
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_steering_spans_record_ids_and_counts_without_input(tmp_path: Path) -> None:
    observability, exporter, tracer_provider = build_observability()
    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=CancelStreamingProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
        observability=observability,
    )
    stream = runtime.start("private", model="test", instructions="private")
    started = await anext(stream)
    while (await anext(stream)).type != EventType.MESSAGE_DELTA:
        pass
    requested = await runtime.steer(started.run_id, "PRIVATE-STEERING")
    _ = [event async for event in stream]
    tracer_provider.force_flush()

    spans = list(exporter.get_finished_spans())
    steering_span = next(span for span in spans if span.name == STEERING_SPAN)
    run_span = next(span for span in spans if span.name == RUN_SPAN)
    assert steering_span.attributes
    assert steering_span.attributes[STEERING_REQUEST_ID] == str(requested.id)
    assert run_span.attributes
    assert run_span.attributes[STEERING_APPLIED_COUNT] == 1
    assert "PRIVATE-STEERING" not in repr([dict(span.attributes or {}) for span in spans])
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_retry_and_undo_spans_export_only_correlation_ids(tmp_path: Path) -> None:
    observability, exporter, tracer_provider = build_observability()
    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=PlainProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
        observability=observability,
    )
    first = [
        event
        async for event in runtime.start(
            "PRIVATE-INPUT", model="test", instructions="PRIVATE-INSTRUCTIONS"
        )
    ]
    retried = [event async for event in runtime.retry(first[0].run_id)]
    _ = [event async for event in runtime.undo(first[0].run_id)]
    tracer_provider.force_flush()

    spans = list(exporter.get_finished_spans())
    retry_span = next(
        span
        for span in spans
        if span.name == RUN_SPAN
        and span.attributes
        and span.attributes.get(RETRY_SOURCE_RUN_ID) == str(first[0].run_id)
    )
    undo_span = next(span for span in spans if span.name == UNDO_SPAN)
    assert retry_span.attributes
    assert retry_span.attributes[RETRY_SOURCE_RUN_ID] == str(first[0].run_id)
    assert retry_span.attributes[MODEL_CAPABILITY_STREAMING] is True
    assert retry_span.attributes[MODEL_CAPABILITY_TOOL_CALLING] is True
    assert retry_span.attributes[MODEL_CAPABILITY_REASONING_EFFORT] is False
    assert retry_span.attributes[MODEL_CAPABILITY_PROMPT_CACHING] is False
    assert undo_span.attributes
    assert undo_span.attributes[UNDO_TARGET_RUN_ID] == str(retried[0].run_id)
    exported = repr([dict(span.attributes or {}) for span in spans])
    assert "PRIVATE-INPUT" not in exported
    assert "PRIVATE-INSTRUCTIONS" not in exported
    assert "PRIVATE-ANSWER" not in exported
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_budget_terminal_span_records_numbers_without_content(tmp_path: Path) -> None:
    observability, exporter, tracer_provider = build_observability()
    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=PlainProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_total_tokens=1),
        observability=observability,
    )

    _ = [
        event
        async for event in runtime.start(
            "PRIVATE-BUDGET-INPUT", model="test", instructions="PRIVATE-INSTRUCTIONS"
        )
    ]
    tracer_provider.force_flush()
    span = next(span for span in exporter.get_finished_spans() if span.name == RUN_SPAN)

    assert span.attributes
    assert span.attributes[RUN_STATUS] == "failed"
    assert span.attributes[BUDGET_DIMENSION] == "total_tokens"
    assert span.attributes[BUDGET_LIMIT] == 1
    assert span.attributes[BUDGET_OBSERVED] == 0
    assert "PRIVATE-BUDGET-INPUT" not in repr(dict(span.attributes))
    assert "PRIVATE-INSTRUCTIONS" not in repr(dict(span.attributes))
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_budget_span_records_only_dimension_and_counts(tmp_path: Path) -> None:
    observability, exporter, tracer_provider = build_observability()
    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=PlainProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_total_tokens=1),
        observability=observability,
    )
    _ = [
        event
        async for event in runtime.start(
            "PRIVATE-BUDGET-INPUT", model="test", instructions="PRIVATE-INSTRUCTIONS"
        )
    ]
    tracer_provider.force_flush()

    run_span = next(span for span in exporter.get_finished_spans() if span.name == RUN_SPAN)
    assert run_span.attributes
    assert run_span.attributes[BUDGET_DIMENSION] == "total_tokens"
    assert run_span.attributes[BUDGET_LIMIT] == 1
    assert run_span.attributes[BUDGET_OBSERVED] == 0
    assert run_span.attributes[RUN_STATUS] == "failed"
    assert "PRIVATE" not in repr(dict(run_span.attributes))
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_reasoning_and_estimated_cost_are_traced_without_content(tmp_path: Path) -> None:
    observability, exporter, tracer_provider = build_observability()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=ReasoningCostProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
        observability=observability,
    )
    pricing = ModelPricing(
        version="trace-v1",
        input_usd_per_million_tokens=Decimal(1_000_000),
        output_usd_per_million_tokens=Decimal(1_000_000),
    )

    _ = [
        event
        async for event in runtime.start(
            "PRIVATE-COST-PROMPT",
            model="test",
            instructions="PRIVATE-COST-INSTRUCTIONS",
            budget=RunBudget(
                max_output_tokens_per_call=10,
                max_cost_usd=Decimal(100),
                pricing=pricing,
                reasoning_effort="low",
            ),
        )
    ]
    tracer_provider.force_flush()
    model_span = next(span for span in exporter.get_finished_spans() if span.name == MODEL_SPAN)

    assert model_span.attributes
    assert model_span.attributes[REASONING_EFFORT] == "low"
    assert model_span.attributes[ESTIMATED_COST_USD] == 5.0
    assert "PRIVATE" not in repr(dict(model_span.attributes))
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_model_route_trace_uses_low_cardinality_evidence_only(tmp_path: Path) -> None:
    observability, exporter, tracer_provider = build_observability()
    route = ModelRoute(
        route_id="safe-route",
        catalog_version="catalog-v1",
        provider="plain",
        model="plain-model",
        capabilities=ModelProviderCapabilities(streaming=True, tool_calling=True),
    )
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=RoutedModelProvider([RouteCandidate(route, PlainProvider())]),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
        observability=observability,
    )

    _ = [
        event
        async for event in runtime.start(
            "PRIVATE-ROUTE-PROMPT", model="auto", instructions="PRIVATE-ROUTE-INSTRUCTIONS"
        )
    ]
    tracer_provider.force_flush()
    model_span = next(span for span in exporter.get_finished_spans() if span.name == MODEL_SPAN)

    assert model_span.attributes
    assert model_span.attributes[MODEL_ROUTE_ID] == "safe-route"
    assert model_span.attributes[MODEL_ROUTE_PROVIDER] == "plain"
    assert model_span.attributes[MODEL_ROUTE_CATALOG_VERSION] == "catalog-v1"
    assert model_span.attributes[MODEL_FALLBACK_COUNT] == 0
    assert "PRIVATE" not in repr(dict(model_span.attributes))
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_context_compaction_span_exposes_counts_and_trust_not_content(
    tmp_path: Path,
) -> None:
    observability, exporter, tracer_provider = build_observability()
    registry = ToolRegistry([EchoTool()])
    runtime = AgentLoop(
        provider=ScriptedProvider(),
        context_builder=DefaultContextBuilder(),
        context_compactor=TraceCompactor(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
            options=RunOptions(
                workspace=tmp_path,
                context_management_v2=False,
                compaction_threshold_tokens=1,
            compaction_keep_recent_items=2,
        ),
        observability=observability,
    )

    _ = [
        event
        async for event in runtime.start(
            "PRIVATE-CONTEXT-INPUT", model="test", instructions="PRIVATE-CONTEXT-INSTRUCTIONS"
        )
    ]
    tracer_provider.force_flush()
    span = next(span for span in exporter.get_finished_spans() if span.name == CONTEXT_SPAN)

    assert span.attributes
    assert span.attributes[CONTEXT_SOURCE_ITEMS] == 1
    assert span.attributes[CONTEXT_TOKENS_BEFORE] > 0
    assert span.attributes[CONTEXT_TOKENS_AFTER] > 0
    assert span.attributes[CONTEXT_TRUST_LEVEL] == "structure_validated_untrusted"
    assert span.attributes[CONTEXT_NESTING_DEPTH] == 1
    assert span.attributes[CONTEXT_SCOPE] == "run"
    assert "PRIVATE" not in repr(dict(span.attributes))
    tracer_provider.shutdown()


@pytest.mark.asyncio
async def test_artifact_read_span_has_ids_and_size_but_no_content(tmp_path: Path) -> None:
    observability, exporter, tracer_provider = build_observability()
    store = InMemoryEventStore()
    blobs = LocalArtifactStore(tmp_path / "artifacts")
    run_id = uuid4()
    stored = await blobs.save_text(run_id, "trace", "PRIVATE-ARTIFACT-CONTENT")
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "", "model": "test", "instructions": ""},
        expected_sequence=0,
    )
    await store.append(
        run_id,
        EventType.ARTIFACT_CREATED,
        {
            "sha256": stored.sha256,
            "total_bytes": stored.total_bytes,
            "media_type": stored.media_type,
            "filename": stored.filename,
            "source_kind": "uploaded",
            "source_call_id": None,
        },
        expected_sequence=1,
        artifact_id=stored.artifact_id,
    )

    _, content = await ArtifactService(store, blobs, observability).read_bytes(
        stored.artifact_id,
        conversation_id=run_id,
    )
    tracer_provider.force_flush()
    span = next(item for item in exporter.get_finished_spans() if item.name == ARTIFACT_READ_SPAN)

    assert content == b"PRIVATE-ARTIFACT-CONTENT"
    assert span.attributes
    assert span.attributes[ARTIFACT_ID] == stored.artifact_id
    assert span.attributes[ARTIFACT_BYTES] == stored.total_bytes
    assert "PRIVATE" not in repr(dict(span.attributes))
    tracer_provider.shutdown()
