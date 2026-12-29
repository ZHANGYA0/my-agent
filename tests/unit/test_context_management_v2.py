from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from my_agent.application.service import AgentService
from my_agent.context.budget import ContextBudget
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.calibration import TokenUsageCalibrator
from my_agent.context.evaluation import measure_context_run
from my_agent.context.media import ContextMediaLimits, estimated_request_bytes, image_references
from my_agent.context.protocol import ContextCompactionResult
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_data_boundary import TOOL_DATA_SYSTEM_RULE
from my_agent.context.tool_summary import SummarySource, ToolSummary
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelInputItem,
    ModelRequest,
    ModelResponse,
    RiskLevel,
    RunBudget,
    RunState,
    TokenUsage,
    ToolCall,
    ToolSpec,
)
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.files import ReadTextFileTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import ResultView
from my_agent.tools.results import LocalToolResultStore, ToolResultChunk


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

    async def execute(self, arguments: dict[str, object], context: ToolExecutionContext) -> str:
        del arguments, context
        return "LOG-DETAIL-" * 500


class _VeryLargeReadOnlyTool(_LargeReadOnlyTool):
    async def execute(self, arguments: dict[str, object], context: ToolExecutionContext) -> str:
        del arguments, context
        # Must still require external capture with the larger inline budget.
        return "LOG-DETAIL-" * 7000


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
    tmp_path: Path,
    provider: _Provider,
    store: InMemoryEventStore,
    compactor: _Compactor,
    *,
    window: int = 4_096,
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
            model_context_window_tokens=window,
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


def test_parallel_tool_calls_are_not_split_by_compaction_boundary() -> None:
    items = [
        ModelInputItem.message("user", "goal"),
        ModelInputItem.message("assistant", "searching"),
        ModelInputItem.tool_call(ToolCall(call_id="a", name="web_fetch", arguments={})),
        ModelInputItem.tool_call(ToolCall(call_id="b", name="web_fetch", arguments={})),
        ModelInputItem.tool_result("a", "web_fetch", "first"),
        ModelInputItem.tool_result("b", "web_fetch", "second"),
        ModelInputItem.message("assistant", "done"),
    ]
    assert AgentLoop._v2_complete_tool_boundary(items, 1, 3) == 2
    assert AgentLoop._v2_complete_tool_boundary(items, 1, 5) == 2
    assert AgentLoop._v2_complete_tool_boundary(items, 1, 6) == 6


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
    assert any(item.context_origin == "compacted_summary" for item in compactor.inputs[-1])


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
    event = next(e for e in third.events if e.type == EventType.CONVERSATION_CONTEXT_COMPACTED)
    for validation, expected in [(None, 1), ({"output_cap_attempts": [4096, 4096]}, 2)]:
        replay = event.model_copy(update={"payload": {**event.payload, "validation": validation}})
        assert (
            measure_context_run(
                [replay], task_succeeded=True, elapsed_seconds=0.1
            ).summary_model_calls
            == expected
        )


@pytest.mark.asyncio
async def test_v2_summary_failure_preserves_original_error(tmp_path: Path) -> None:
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
    assert third.events[-1].type == EventType.RUN_FAILED
    assert "ValueError: summary unavailable" in third.state.error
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
async def test_v2_oversized_current_batch_goes_to_rolling_summary(tmp_path: Path) -> None:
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
            # The entire input window is 1536 here, so use a smaller fixed notice.
            context_recovery_index_max_tokens=640,
            max_output_tokens_per_call=512,
        ),
    )
    result = await AgentService(runtime, store).start("inspect", model="test", instructions="safe")
    assert result.state.status.value == "completed"
    assert len(compactor.inputs) == 1
    assert len(provider.requests) == 2
    event = next(e for e in result.events if e.type == EventType.CONTEXT_COMPACTED)
    assert event.payload["source"]["retention"]["kept_model_cycles"] == 0
    assert event.payload["recovery_manifest"]["entries"][0]["call_id"] == "large-1"
    assert not any(e.type == EventType.TOOL_RESULT_SUMMARY for e in result.events)
    assert provider.requests[1].items[0].content == "inspect"
    saved = next(event for event in result.events if event.type == EventType.TOOL_COMPLETED)
    assert "LOG-DETAIL-" in saved.payload["output"]
    metrics = measure_context_run(
        result.events, task_succeeded=result.state.output == "done", elapsed_seconds=0.1
    )
    assert metrics.task_succeeded
    assert metrics.model_calls == 2
    assert metrics.input_tokens == 220
    assert metrics.summary_count == 1
    assert metrics.summary_model_calls == 0  # The stub did not report model usage.
    assert metrics.tool_result_reads == 0


@pytest.mark.asyncio
async def test_failed_result_capture_warns_without_rerunning_tool(tmp_path: Path) -> None:
    registry = ToolRegistry([_VeryLargeReadOnlyTool()])
    executor = DefaultToolExecutor(registry, result_store=_FailingResultStore())
    outcome = await executor.execute_with_artifacts(
        ToolCall(call_id="large-1", name="large_result", arguments={}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert "LOG-DETAIL-" in outcome.output
    # Full output survives in the event even if the additional blob copy fails.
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
        event.type == EventType.TURN_COMPLETED and event.payload.get("outcome") == "context_retry"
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
        event.type == EventType.RUN_STARTED and event.payload.get("input") == "original request"
        for event in conversation
    )


def _image_result(index: int, *, name: str = "view_pdf_page") -> ModelInputItem:
    return ModelInputItem.tool_result(
        f"image-{index}",
        name,
        json.dumps(
            {
                "path": "evidence.pdf",
                "page": index + 1,
                "rendered_path": f"page-{index}.png",
                "image_input": {
                    "source_path": f"C:/workspace/page-{index}.png",
                    "sha256": str(index) * 64,
                    "total_bytes": 100,
                    "region": {"x": 3, "y": 5, "width": 10, "height": 20},
                },
            }
        ),
    )


@pytest.mark.parametrize("structured", [False, True])
def test_cached_summary_counts_saved_view_before_preview_and_formatting(
    tmp_path: Path,
    structured: bool,
) -> None:
    runtime = _runtime(tmp_path, _Provider([]), InMemoryEventStore(), _Compactor())
    run_id = uuid4()
    text = "第一行🙂\n" * 12_000
    raw = json.dumps({"body": text, "total_chars": 99}) if structured else text
    original = ModelInputItem.tool_result("large", "report", raw)
    digest = ToolSummary(description="report", summary="details")
    req = runtime._v2_compaction_request(
        [original],
        "test",
        run_id,
        {(run_id, "large"): digest},
    )
    meta = decode_tool_result(req.items[0].content or "")
    view = ResultView.from_text(raw)
    assert meta["summary_scope"] == "partial"
    assert meta["saved_result"]["total_lines"] == len(view.starts)
    assert meta["saved_result"]["total_chars"] == len(view.text)
    assert "total_bytes_in_event" not in meta
    assert meta["saved_result"]["ref"] == f"tool-event://{run_id}/large"
    assert original.content == raw


def test_range_summary_measures_only_the_saved_result(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _Provider([]), InMemoryEventStore(), _Compactor())
    run_id = uuid4()
    args = {"path": "source.txt", "start_line": 201, "line_count": 200}
    call = ToolCall(call_id="range", name="read_text_file", arguments=args)
    text = "".join(
        f"{n}: extended record with enough detail to benefit from a summary - 示例内容\n"
        for n in range(201, 251)
    )
    raw = ModelInputItem.tool_result("range", "read_text_file", text)
    req = runtime._v2_compaction_request(
        [ModelInputItem.tool_call(call), raw],
        "test",
        run_id,
        {(run_id, "range"): ToolSummary(description="file", summary="data")},
    )
    meta = decode_tool_result(req.items[-1].content or "")
    assert meta["summary_scope"] == "partial"
    assert meta["saved_result"]["total_lines"] == 50
    assert meta["saved_result"]["total_chars"] == len(text)


async def test_file_preview_summary_keeps_visible_range_and_full_saved_size(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, _Provider([]), InMemoryEventStore(), _Compactor())
    ctx = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    text = "长行内容\r\n" * 20_000
    (tmp_path / "large.txt").write_bytes(text.encode())
    args = {"path": "large.txt"}
    call = ToolCall(call_id="large", name="read_text_file", arguments=args)
    output = await ReadTextFileTool().execute(args, ctx)
    item = ModelInputItem.tool_result(call.call_id, call.name, json.dumps(output))
    items = [ModelInputItem.tool_call(call), item]
    preview = decode_tool_result(runtime._tool_delivery_items(items, ctx.run_id)[1].content or "")
    req = runtime._v2_compaction_request(
        items,
        "test",
        ctx.run_id,
        {(ctx.run_id, call.call_id): ToolSummary(description="file", summary="preview")},
    )
    meta = decode_tool_result(req.items[-1].content or "")
    assert meta["source_file"] == {
        "path": "large.txt",
        "total_lines": 20_000,
        "total_chars": len(text),
    }
    assert meta["range_in_source_file"]["returned_chars"] == len(preview["content"]) < len(text)
    assert meta["range_in_source_file"] == preview["range_in_source_file"]
    assert meta["range_in_source_file"]["end_line"] < 20_000
    assert meta["saved_result"] == preview["saved_result"]
    assert meta["saved_result"]["total_chars"] == len(text)
    assert meta["summary_scope"] == "partial"


@pytest.mark.parametrize("legacy", [False, True])
async def test_saved_line_one_is_source_line_300_even_after_file_change(
    tmp_path: Path,
    legacy: bool,
) -> None:
    events = InMemoryEventStore()
    runtime = _runtime(tmp_path, _Provider([]), events, _Compactor())
    ctx = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    path = tmp_path / "report.txt"
    path.write_bytes("".join(f"value {n}\n" for n in range(1, 1025)).encode())
    args = {"path": path.name, "start_line": 300, "line_count": 200}
    call = ToolCall(call_id="range", name="read_text_file", arguments=args)
    output = await ReadTextFileTool().execute(args, ctx)
    if legacy:
        output["range_in_source_file"].pop("returned_chars")
        output = {
            "total_lines": 1024,
            **output["range_in_source_file"],
            "content": output["content"],
        }
    raw = json.dumps(output)
    await events.append(
        ctx.run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": call.model_dump(mode="json"),
            "output": raw,
            "output_format": "complete-v1",
        },
    )
    req = runtime._v2_compaction_request(
        [ModelInputItem.tool_call(call), ModelInputItem.tool_result(call.call_id, call.name, raw)],
        "test",
        ctx.run_id,
        {(ctx.run_id, call.call_id): ToolSummary(description="table", summary="values")},
    )
    meta = decode_tool_result(req.items[-1].content or "")
    assert meta["source_file"] == {
        "path": "report.txt",
        "total_lines": 1024,
        **({} if legacy else {"total_chars": len(path.read_bytes().decode())}),
    }
    assert meta["range_in_source_file"] == {
        "start_line": 300,
        "end_line": 499,
        "has_more": True,
        "next_start_line": 500,
        **({} if legacy else {"returned_chars": len(output["content"])}),
    }
    saved = meta["saved_result"]
    assert saved["total_lines"] == 200 and saved["total_chars"] == len(output["content"])
    assert meta["summary_scope"] == "partial"
    path.write_bytes(b"changed")
    store = LocalToolResultStore(tmp_path / "store")
    page = await ReadToolResultTool(store, events).execute(
        {"ref": saved["ref"], "start_line": 1, "limit": 1},
        ctx,
    )
    assert page["content"] == "300: value 300\n"
    hits = await SearchToolResultTool(store, events).execute(
        {"ref": saved["ref"], "query": "value 499"},
        ctx,
    )
    assert hits["matches"][0]["line"] == 200


def test_minimal_cleanup_protects_current_reads_and_searches_only_in_their_run(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, _Provider([]), InMemoryEventStore(), _Compactor())
    run_id, prior_id = uuid4(), uuid4()
    old = ModelInputItem.tool_result("read", "read_text_file", "old" * 3000)
    old.source_run_id = prior_id
    previous = ModelInputItem.tool_result("previous", "read_text_file", "prior" * 1000)
    current = [
        ModelInputItem.tool_result("read", "tool_result_read", "raw" * 1500),
        ModelInputItem.tool_result("search", "tool_result_search", "match" * 1000),
    ]
    request = ModelRequest(model="test", instructions="", items=[old, previous, *current])
    protected = frozenset({"read", "search"})
    pending: list[SummarySource] = []
    masked = runtime._v2_mask_tool_results(
        request,
        run_id,
        6500,
        protected_calls=protected,
        pending=pending,
    )
    assert runtime._v2_request_fits(masked, 6500)
    assert [source.key for source in pending] == [(prior_id, "read")]
    saved = decode_tool_result(masked.items[0].content or "")["saved_result"]
    assert saved["total_chars"] == 9000
    assert masked.items[1:] == request.items[1:]
    pending.clear()
    oversized = runtime._v2_mask_tool_results(
        request,
        run_id,
        1000,
        protected_calls=protected,
        pending=pending,
    )
    assert not runtime._v2_request_fits(oversized, 1000)
    assert oversized.items[-2:] == current
    assert [source.key for source in pending] == [(prior_id, "read"), (run_id, "previous")]


def test_unified_cleanup_is_fifo_across_text_and_images_and_preserves_sources(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, _Provider([]), InMemoryEventStore(), _Compactor())
    run_id = uuid4()
    items = [
        ModelInputItem.tool_result("log", "command", "log" * 1000),
        *[_image_result(index) for index in range(5)],
    ]
    request = ModelRequest(model="test", instructions="safe", items=items)
    before = request.model_dump_json()
    # The budget fits after clearing the text and three images.
    masked = runtime._v2_mask_tool_results(request, run_id, 19_000)
    assert runtime._v2_request_fits(masked, 19_000)
    assert all("old_tool_result_cleared" in (item.content or "") for item in masked.items[:4])
    assert sum(len(image_references(item)) for item in masked.items) == 2
    location = decode_tool_result(masked.items[1].content or "{}")["image_locations"][0]
    assert location["path"] == "evidence.pdf" and location["page"] == 1
    assert location["region"] == {"x": 3, "y": 5, "width": 10, "height": 20}
    assert "tool-event://" in (masked.items[1].content or "")
    assert request.model_dump_json() == before


def test_request_prefix_is_unchanged_when_new_images_fit(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _Provider([]), InMemoryEventStore(), _Compactor())
    first = ModelRequest(
        model="test", instructions="safe", items=[_image_result(index) for index in range(5)]
    )
    expanded = first.model_copy(update={"items": [*first.items, _image_result(5)]})
    before = runtime._v2_mask_tool_results(first, uuid4(), 100_000)
    after = runtime._v2_mask_tool_results(expanded, uuid4(), 100_000)
    assert after.items[:5] == before.items
    assert len(image_references(after.items[-1])) == 1


def test_provider_media_cap_triggers_cleanup_even_with_token_room(tmp_path: Path) -> None:
    class _LimitedProvider(_Provider):
        def context_media_limits(self, request: ModelRequest) -> ContextMediaLimits:
            return ContextMediaLimits(max_image_count=3)

    runtime = _runtime(tmp_path, _LimitedProvider([]), InMemoryEventStore(), _Compactor())
    request = ModelRequest(
        model="test", instructions="safe", items=[_image_result(index) for index in range(6)]
    )
    assert not runtime._v2_request_fits(request, 100_000)
    masked = runtime._v2_mask_tool_results(request, uuid4(), 100_000)
    assert runtime._v2_request_fits(masked, 100_000)
    assert sum(len(image_references(item)) for item in masked.items) == 3


def test_media_request_bytes_account_for_base64_and_crop_reencoding() -> None:
    item = _image_result(1)
    request = ModelRequest(model="test", instructions="", items=[item])
    assert estimated_request_bytes(request) > 16_384 + 4 * (10 * 20 * 4) // 3
    assert not ContextMediaLimits(max_request_bytes=16_384).fits(request)
    assert ContextMediaLimits(max_request_bytes=100_000).fits(request)


def test_all_document_images_are_counted_without_a_three_image_estimator_cap() -> None:
    item = ModelInputItem.tool_result(
        "pages",
        "read_document",
        json.dumps(
            {
                "document_images": [
                    {"page": index, "image_input": {"source_path": f"/{index}"}}
                    for index in range(7)
                ],
            }
        ),
    )
    estimator = HeuristicTokenEstimator()
    assert (
        estimator.estimate_items([item]) - estimator.estimate_items([item], include_media=False)
        == 7 * 8_192
    )


def test_untrusted_image_keeps_valid_json_and_untrusted_boundary() -> None:
    item = _image_result(0).model_copy(update={"context_trust": "untrusted_external"})
    request = DefaultContextBuilder().build(
        RunState(run_id=uuid4(), model="test", instructions="safe", items=[item]), []
    )
    assert len(image_references(request.items[0])) == 1
    assert TOOL_DATA_SYSTEM_RULE in request.instructions


def test_image_recovery_locations_survive_repeated_summaries_without_llm_help() -> None:
    run_id = uuid4()
    first = AgentLoop._v2_image_recovery_summary(
        ModelInputItem.message("user", "Summary omitted all images"), [_image_result(0)], run_id
    )
    second = AgentLoop._v2_image_recovery_summary(
        ModelInputItem.message("user", "Another summary omitted all images"),
        [first, _image_result(1), _image_result(0)],
        run_id,
    )
    assert len(second.context_image_refs) == 2
    assert [location["page"] for location in second.context_image_refs] == [1, 2]
    assert "pixels are NOT" in (second.content or "")
    assert "tool-event://" in (second.content or "")
    restored = ModelInputItem.model_validate_json(second.model_dump_json())
    assert restored.context_image_refs == second.context_image_refs


@pytest.mark.asyncio
async def test_summary_keeps_latest_three_user_rounds_not_three_messages(tmp_path: Path) -> None:
    provider = _Provider(["a" * 5000, "b" * 5000, "c" * 5000, "d" * 5000, "done"])
    compactor, store = _Compactor(), InMemoryEventStore()
    service = AgentService(_runtime(tmp_path, provider, store, compactor, window=8192), store)
    first = await service.start("round-1", model="test", instructions="safe")
    conversation_id = first.state.conversation_id
    assert conversation_id is not None
    results = []
    for index in range(2, 6):
        results.append(
            await service.follow_up(
                conversation_id, f"round-{index}", model="test", instructions="safe"
            )
        )
    events = [
        event
        for result in results
        for event in result.events
        if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
    ]
    assert events
    assert all(event.payload["source"]["retention"]["kept_recent_rounds"] == 3 for event in events)
    assert all(
        item.content not in {"round-3", "round-4", "round-5"}
        for batch in compactor.inputs
        for item in batch
    )
    assert {"round-3", "round-4", "round-5"}.issubset(
        {item.content for item in provider.requests[-1].items}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("reply_size", "expected_rounds"), [(2300, 2), (4000, 1)])
async def test_summary_reduces_retained_rounds_only_when_capacity_requires_it(
    tmp_path: Path,
    reply_size: int,
    expected_rounds: int,
) -> None:
    provider = _Provider(["a" * reply_size, "b" * reply_size, "done"])
    compactor, store = _Compactor(), InMemoryEventStore()
    service = AgentService(_runtime(tmp_path, provider, store, compactor), store)
    first = await service.start("round-1", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    second_request = "round-2" + (" context" * 100 if expected_rounds == 1 else "")
    second = await service.follow_up(
        first.state.conversation_id, second_request, model="test", instructions="safe"
    )
    result = (
        second
        if expected_rounds == 1
        else await service.follow_up(
            first.state.conversation_id, "round-3", model="test", instructions="safe"
        )
    )
    event = next(
        event for event in result.events if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
    )
    assert event.payload["source"]["retention"]["kept_recent_rounds"] == expected_rounds
    assert result.state.status.value == "completed"
    assert provider.requests[-1].items[-1].content == (
        second_request if expected_rounds == 1 else "round-3"
    )


@pytest.mark.asyncio
async def test_long_current_round_preserves_three_recent_model_tool_cycles(tmp_path: Path) -> None:
    compactor, store = _Compactor(), InMemoryEventStore()
    runtime = _runtime(tmp_path, _Provider([]), store, compactor, window=65_536)
    run_id = uuid4()
    await store.append(
        run_id, EventType.RUN_STARTED, {"input": "goal", "model": "test", "instructions": "safe"}
    )
    items = [ModelInputItem.message("user", "goal")]
    for index in range(5):
        items.extend(
            [
                ModelInputItem.reasoning(f"reason-{index}"),
                ModelInputItem.tool_call(ToolCall(call_id=str(index), name="echo", arguments={})),
                ModelInputItem.tool_result(str(index), "echo", f"result-{index}"),
            ]
        )
    event = await runtime._v2_compact_current(
        run_id, RunState(run_id=run_id, model="test", items=items)
    )
    assert event is not None
    assert event.payload["source"]["retention"]["kept_model_cycles"] == 3
    assert {item.call_id for item in compactor.inputs[0] if item.kind == "tool_call"} == {"0", "1"}
    assert all(item.content != "goal" for item in compactor.inputs[0])


@pytest.mark.parametrize("notice_budget", [128, 2048])
async def test_current_compaction_preserves_sources_or_keeps_original_history(
    tmp_path: Path,
    notice_budget: int,
) -> None:
    compactor, store, run_id = _Compactor(), InMemoryEventStore(), uuid4()
    runtime = _runtime(tmp_path, _Provider([]), store, compactor, window=65_536)
    runtime._options = replace(runtime._options, context_recovery_index_max_tokens=notice_budget)
    await store.append(
        run_id, EventType.RUN_STARTED, {"input": "goal", "model": "test", "instructions": "safe"}
    )
    items = [ModelInputItem.message("user", "goal")]
    for index in range(5):
        call = ToolCall(
            call_id=str(index), name="read_text_file", arguments={"path": f"guide-{index}.md"}
        )
        output = f"EXACT-SOURCE-{index}\n" * 500
        await store.append(
            run_id,
            EventType.TOOL_COMPLETED,
            {
                "call": call.model_dump(mode="json"),
                "output": output,
                "output_format": "complete-v1",
            },
        )
        items.extend(
            [
                ModelInputItem.tool_call(call),
                ModelInputItem.tool_result(call.call_id, call.name, output),
            ]
        )
    before = [item.model_dump_json() for item in items]
    event = await runtime._v2_compact_current(
        run_id, RunState(run_id=run_id, model="test", items=items)
    )
    if notice_budget == 128:
        assert event is None
        failure = (await store.load(run_id))[-1]
        assert failure.type == EventType.CONTEXT_COMPACTION_FAILED
        assert "entry point" in failure.payload["error"]
        assert not any("recovery_manifest" in e.payload for e in await store.load(run_id))
    else:
        assert event is not None
        manifest = event.payload["recovery_manifest"]
        assert {entry["call_id"] for entry in manifest["entries"]} == {"0", "1"}
        assert "EXACT-SOURCE" not in event.payload["replacement"]["content"]
        assert event.payload["recovery"]["estimated_notice_tokens"] <= notice_budget
        assert (
            event.payload["recovery"]["estimated_replacement_tokens"]
            < event.payload["recovery"]["estimated_source_tokens"]
        )
    assert [item.model_dump_json() for item in items] == before


@pytest.mark.asyncio
async def test_latest_user_correction_is_not_summarized_at_the_cut_start(tmp_path: Path) -> None:
    compactor, store = _Compactor(), InMemoryEventStore()
    runtime = _runtime(tmp_path, _Provider([]), store, compactor, window=65_536)
    run_id = uuid4()
    await store.append(
        run_id, EventType.RUN_STARTED, {"input": "goal", "model": "test", "instructions": "safe"}
    )
    items = [
        ModelInputItem.message("user", "goal"),
        ModelInputItem.message("user", "correction: never change files"),
    ]
    for index in range(5):
        items.extend(
            [
                ModelInputItem.reasoning(f"reason-{index}"),
                ModelInputItem.tool_call(ToolCall(call_id=str(index), name="echo", arguments={})),
                ModelInputItem.tool_result(str(index), "echo", f"result-{index}"),
            ]
        )
    before = [item.model_dump_json() for item in items]
    event = await runtime._v2_compact_current(
        run_id, RunState(run_id=run_id, model="test", items=items)
    )
    assert event is not None
    assert event.payload["source"]["item_start"] == 2
    assert event.payload["source"]["retention"]["kept_model_cycles"] == 3
    assert all(
        item.content not in {"goal", "correction: never change files"}
        for item in compactor.inputs[0]
    )
    assert [item.model_dump_json() for item in items] == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "last", "counts"), [(2300, "third", [2]), (1800, "third" * 350, [2, 4])]
)
async def test_oversized_summary_only_retries_a_strictly_larger_prefix(
    tmp_path: Path, size: int, last: str, counts: list[int]
) -> None:
    class _OversizedCompactor(_UsageCompactor):
        async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
            result = await super().compact(items)
            return result.model_copy(
                update={
                    "replacement": ModelInputItem.message("user", "oversized" * 2000),
                }
            )

    provider, compactor, store = (
        _Provider(["a" * size, "b" * size]),
        _OversizedCompactor(),
        (InMemoryEventStore()),
    )
    service = AgentService(_runtime(tmp_path, provider, store, compactor), store)
    first = await service.start("first", model="test", instructions="safe")
    assert first.state.conversation_id is not None
    await service.follow_up(
        first.state.conversation_id, "second", model="test", instructions="safe"
    )
    result = await service.follow_up(
        first.state.conversation_id, last, model="test", instructions="safe"
    )
    assert [len(group) for group in compactor.inputs] == counts
    assert not any(
        event.type == EventType.CONVERSATION_CONTEXT_COMPACTED for event in result.events
    )
    assert any(
        event.type == EventType.CONTEXT_COMPACTION_FAILED
        and event.payload.get("reason") == "summary_insufficient_reduction"
        for event in result.events
    )
    assert result.events[-1].type == EventType.RUN_FAILED
    assert result.events[-1].payload["reason"] == "summary_insufficient_reduction"
    assert result.state.usage.input_tokens == 80 * len(counts)
    assert measure_context_run(
        result.events, task_succeeded=False, elapsed_seconds=0
    ).summary_model_calls == len(counts)


@pytest.mark.asyncio
async def test_real_image_tool_results_reach_ark_wire_and_can_be_reread_after_cleanup(
    tmp_path: Path,
) -> None:
    import base64
    import hashlib

    from PIL import Image

    from my_agent.models.providers.volcengine import VolcengineResponsesProvider
    from my_agent.tools.builtin.images import ViewImageTool

    class _ImageProvider:
        name = "image-wire-test"

        def __init__(self) -> None:
            self.requests: list[ModelRequest] = []
            self.wire: list[dict[str, object]] = []
            self.adapter = VolcengineResponsesProvider("not-a-real-key", client=AnyClient())

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            self.wire.append(self.adapter._request_arguments(request))
            # Keep each batch under the aggregate pixel budget. The five
            # images still accumulate in one request before FIFO cleanup.
            start = 2 * (len(self.requests) - 1)
            if start < 5:
                return ModelResponse(
                    tool_calls=[
                        ToolCall(
                            call_id=f"view-{index}",
                            name="view_image",
                            arguments={"path": f"{index}.png"},
                        )
                        for index in range(start, min(start + 2, 5))
                    ]
                )
            return ModelResponse(final_text="done")

    class AnyClient:
        """No network methods: this test cannot accidentally call a paid API."""

    for index in range(5):
        Image.new("RGB", (16, 16), (index * 40, 20, 30)).save(tmp_path / f"{index}.png")
    provider, store = _ImageProvider(), InMemoryEventStore()
    registry = ToolRegistry([ViewImageTool()])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(max_output_tokens=512),
        context_compactor=_Compactor(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(
            workspace=tmp_path, model_context_window_tokens=65_536, max_output_tokens_per_call=512
        ),
    )
    result = await AgentService(runtime, store).start("inspect", model="test", instructions="safe")
    assert result.state.output == "done"
    wire_items: Any = provider.wire[-1]["input"]
    images = [
        part
        for item in wire_items
        if item.get("type") == "function_call_output"
        for part in item["output"]
        if part.get("type") == "input_image"
    ]
    assert len(images) == 5
    decoded = [base64.b64decode(image["image_url"].split(",", 1)[1]) for image in images]
    assert {hashlib.sha256(value).hexdigest() for value in decoded} == {
        hashlib.sha256((tmp_path / f"{index}.png").read_bytes()).hexdigest() for index in range(5)
    }
    masked = runtime._v2_mask_tool_results(provider.requests[-1], result.state.run_id, 18_000)
    assert len([item for item in masked.items if image_references(item)]) == 1
    old_result = next(
        item for item in masked.items if item.call_id == "view-0" and item.kind == "tool_result"
    )
    location = decode_tool_result(old_result.content or "{}")["image_locations"][0]
    reread = await ViewImageTool().execute(
        {"path": location["path"]},
        ToolExecutionContext(run_id=result.state.run_id, workspace=tmp_path),
    )
    restored = masked.model_copy(
        update={
            "items": [
                *masked.items,
                ModelInputItem.tool_result("reread", "view_image", json.dumps(reread)),
            ]
        }
    )
    restored_wire: Any = provider.adapter._request_arguments(restored)["input"]
    fresh = next(item for item in restored_wire if item.get("call_id") == "reread")
    assert any(part.get("type") == "input_image" for part in fresh["output"])
