"""Shared-window regression cases for rolling summaries and complete tool batches."""

import json
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.compactor import LLMContextCompactor
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_delivery import TOOL_BATCH_TOKENS, project_tool_batches
from my_agent.context.tool_summary import PROMPT, ToolSummary
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelInputItem,
    ModelRequest,
    ModelResponse,
    RunState,
    TokenUsage,
    ToolCall,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.files import ReadTextFileTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


class Script:
    name = "offline"

    def __init__(self, batches=()):
        self.batches = iter(batches)
        self.requests = []
        self.rolling = []
        self.digests = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        if request.instructions == PROMPT:
            self.digests.append(request)
            return ModelResponse(final_text='{"description":"file","summary":"data"}')
        if request.instructions == LLMContextCompactor.PROMPT:
            self.rolling.append(request)
            assert HeuristicTokenEstimator().estimate_request(request) <= 53_017
            return ModelResponse(final_text='{"goal":"continue"}')
        self.requests.append(request)
        calls = next(self.batches, ())
        if not calls:
            return ModelResponse(final_text="done")
        return ModelResponse(
            tool_calls=[
                ToolCall(call_id=f"r{i}", name="read_text_file", arguments={"path": f"{i}.txt"})
                for i in calls
            ]
        )


def runtime(root: Path, provider: Script, window=64_000):
    store = InMemoryEventStore()
    saved = LocalToolResultStore(root / "saved")
    reader = ReadToolResultTool(saved, store)
    registry = ToolRegistry([ReadTextFileTool(), reader, SearchToolResultTool(saved, store)])
    loop = AgentLoop(
        provider=provider,
        registry=registry,
        executor=DefaultToolExecutor(registry, result_store=saved),
        event_store=store,
        policy=DefaultPolicyEngine(),
        context_builder=DefaultContextBuilder(),
        context_compactor=LLMContextCompactor(
            provider, "offline", max_output_tokens=4096, max_retry_output_tokens=8192
        ),
        options=RunOptions(
            workspace=root, model_context_window_tokens=window, max_output_tokens_per_call=8192
        ),
    )
    return loop, AgentService(loop, store), reader


def test_forecast_counts_inert_wrappers_retry_and_only_current_run(tmp_path):
    loop, _, _ = runtime(tmp_path, Script())
    items = [ModelInputItem.message("user", "task" * 2000)]
    for i in range(30):
        call = ToolCall(call_id=str(i), name="read_text_file", arguments={"path": "p"})
        items.extend(
            [ModelInputItem.tool_call(call), ModelInputItem.tool_result(str(i), call.name, "ok")]
        )
    state = RunState(run_id=uuid4(), model="offline", items=items)
    request = ModelRequest(
        model="offline",
        instructions="main" * 800,
        items=items,
        tools=loop.tool_specs,
        max_output_tokens=8192,
    )
    f = loop._v2_summary_forecast(state, loop._default_budget(), request, {}, frozenset(), [])
    transport = loop._context_compactor.transport_request_for(items[1:])
    assert f.input_tokens == HeuristicTokenEstimator().estimate_request(transport)
    assert f.input_budget == 53_017
    assert f.required == f.input_tokens + 8192 + 20_480
    assert f.excess == 0
    # Endpoint equality is allowed, the very next estimated token is not.
    state.items.append(ModelInputItem.message("assistant", "x"))

    def forecast():
        return loop._v2_summary_forecast(
            state, loop._default_budget(), request, {}, frozenset(), []
        )

    state.items[-1].content += "x" * (3 * (53_017 - forecast().required))
    assert forecast().required == 53_017
    state.items[-1].content += "xxx"
    assert forecast().excess == 1
    request.tools = []
    assert forecast().tool_results == 0


async def test_guard_rolls_before_main_overflows_and_keeps_call_pairs(tmp_path):
    # Individually small outputs: even the no-digest notice would increase them.
    provider = Script([range(i, i + 10) for i in range(0, 100, 10)])
    for i in range(100):
        (tmp_path / f"{i}.txt").write_text("record " * 50)
    _, service, _ = runtime(tmp_path, provider)
    result = await service.start("inspect files", model="offline", instructions="")
    assert result.state.output == "done", result.state.error
    assert provider.rolling
    for req in provider.requests:
        assert HeuristicTokenEstimator().estimate_request(req) < 53_017
    for req in provider.rolling:
        text = req.model_dump_json()
        assert text.count("Historical tool call") == text.count("Historical tool result")
    events = [e for e in result.events if e.type == EventType.CONTEXT_COMPACTED]
    assert all(e.payload["source"]["retention"]["kept_model_cycles"] == 3 for e in events)
    assert len(provider.requests) == 11


async def test_oversized_turn_is_atomic_recoverable_and_replayable(tmp_path):
    provider = Script([(0, 1, 2, 3), (4,)])
    for i in (0, 1, 2, 4):
        (tmp_path / f"{i}.txt").write_text(f"evidence-{i}\n" + "x" * 22000)
    loop, service, reader = runtime(tmp_path, provider)
    result = await service.start("inspect", model="offline", instructions="")
    assert result.state.output == "done", result.state.error
    rid = result.state.run_id
    assert not provider.digests and not provider.rolling
    assert len(provider.requests) == 3
    replay = reduce_run(result.events)
    views = [
        provider.requests[-1].items,
        DefaultContextBuilder().build(replay, loop.tool_specs).items,
        loop._v2_compaction_request(replay.items, "offline", rid, {}).items,
    ]
    for items in views:
        results = [x for x in items if x.kind == "tool_result"]
        assert [x.batch_omitted for x in results] == [True] * 4 + [False]
        assert "evidence-4" in results[-1].content
        assert sum("Batch result limit" in x.content for x in results) == 1
        assert HeuristicTokenEstimator().estimate_items(results[:4]) <= TOOL_BATCH_TOKENS
        for x in results[:4]:
            data = decode_tool_result(x.content)
            assert data["result_ref"] == f"tool-event://{rid}/{x.call_id}"
            assert data["status"] == ("failed" if x.call_id == "r3" else "completed")
            assert "evidence-" not in x.content
    (tmp_path / "1.txt").write_text("changed")
    page = await reader.execute(
        {"ref": f"tool-event://{rid}/r1", "start_line": 1, "limit": 1},
        ToolExecutionContext(run_id=rid, workspace=tmp_path),
    )
    assert "evidence-1" in page["content"]


def test_batch_counts_media_and_never_advertises_a_denied_result():
    items = [
        ModelInputItem.tool_result(
            str(i), "view_image", json.dumps({"image_input": {"path": "image.png"}})
        )
        for i in range(3)
    ]
    denied = ModelInputItem.tool_result("denied", "write_file", "denied", is_error=True)
    denied.tool_recovery_error = "denied"
    unknown = ModelInputItem.tool_result("lost", "write_file", "unknown", is_error=True)
    unknown.tool_execution_status = "unknown"
    items.extend([unknown, denied])
    calls = [ModelInputItem.tool_call(ToolCall(call_id=i.call_id, name=i.name)) for i in items]
    projected = project_tool_batches([*calls, *items], uuid4(), {}, None, "offline")[len(calls) :]
    assert all(x.batch_omitted for x in projected)
    assert "tool_result_read" not in projected[0].content
    assert decode_tool_result(projected[-2].content)["status"] == "unknown"
    assert "result_ref" not in projected[-1].content
    assert decode_tool_result(projected[-1].content)["status"] == "denied"
    assert all(not item.batch_omitted for item in items)


async def test_impossible_receipts_stop_before_dispatch(tmp_path):
    provider = Script([range(300)])
    _, service, _ = runtime(tmp_path, provider)
    result = await service.start("inspect", model="offline", instructions="")
    assert result.events[-1].payload["dimension"] == "tool_result_batch"
    assert not any(e.type == EventType.TOOL_STARTED for e in result.events)


async def test_impossible_reserve_diagnosed_before_first_request(tmp_path):
    provider = Script()
    _, service, _ = runtime(tmp_path, provider, window=32_768)
    result = await service.start("inspect", model="offline", instructions="")
    assert not provider.requests
    assert result.events[-1].payload["dimension"] == "summary_context_window"
    assert result.events[-1].payload["observed"] > result.events[-1].payload["limit"]


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("digest", [None, ToolSummary(description="file", summary="ok")])
def test_no_tool_replacement_can_expand_a_short_result(tmp_path, cached, digest):
    loop, _, _ = runtime(tmp_path, Script())
    rid = uuid4()
    item = ModelInputItem.tool_result("r", "command", "exit 1", is_error=True)
    req = ModelRequest(model="offline", instructions="", items=[item])
    out = loop._v2_mask_tool_results(
        req, rid, 0, summaries={(rid, "r"): digest}, cached_only=cached
    )
    assert out.items == [item]


async def seed_cycles(loop: AgentLoop, count: int, raw: str) -> RunState:
    rid = uuid4()
    await loop._event_store.append(
        rid, EventType.RUN_STARTED, {"input": "task", "model": "offline", "instructions": ""}
    )
    items = [ModelInputItem.message("user", "task")]
    for i in range(count):
        call = ToolCall(call_id=str(i), name="read_text_file", arguments={"path": f"{i}.txt"})
        output = json.dumps({"content": raw + str(i)})
        await loop._event_store.append(
            rid,
            EventType.TOOL_COMPLETED,
            {
                "call": call.model_dump(mode="json"),
                "output": output,
                "output_format": "complete-v1",
            },
        )
        items += [
            ModelInputItem.tool_call(call),
            ModelInputItem.tool_result(str(i), call.name, output),
        ]
    return RunState(run_id=rid, model="offline", items=items)


async def test_plan_reserves_index_after_reusing_cached_receipts(tmp_path):
    provider = Script()
    loop, _, _ = runtime(tmp_path, provider)
    state = await seed_cycles(loop, 4, "large data " * 1300)
    cache = {
        (state.run_id, "0"): ToolSummary(description="existing digest", summary="saved evidence")
    }
    event = await loop._v2_compact_current(state.run_id, state, cache, forecast_excess=169)
    assert event is not None
    a, b = event.payload["source"]["attempts"]
    assert a["kept_model_cycles"] == 3 and a["skipped"] == "insufficient_space"
    assert a["visible_tokens"] < 2048 and a["recovery_reserve"] == 2048
    assert b["kept_model_cycles"] == 2 and b["replacement_budget"] > 0
    assert len(provider.rolling) == 1
    assert "existing digest" in provider.rolling[0].model_dump_json()
    assert [e["call_id"] for e in event.payload["recovery_manifest"]["entries"]] == ["0", "1"]
    assert len(provider.digests) == 1


class ControlledSummary(Script):
    def __init__(self, answers, batches=()):
        super().__init__(batches)
        self.answers = iter(answers)

    async def generate(self, request):
        if request.instructions.startswith(LLMContextCompactor.PROMPT):
            self.rolling.append(request)
            return ModelResponse(
                final_text=next(self.answers), usage=TokenUsage(input_tokens=100, output_tokens=12)
            )
        return await super().generate(request)


async def test_insufficient_net_saving_expands_original_prefix_once(tmp_path):
    # Fits the old prefix but leaves too little saving after reserving the full index.
    provider = ControlledSummary([json.dumps({"goal": "bad-prefix-" * 350}), '{"goal":"ok"}'])
    loop, _, _ = runtime(tmp_path, provider)
    state = await seed_cycles(loop, 4, "x" * 9600)
    before = state.model_dump_json()
    event = await loop._v2_compact_current(state.run_id, state, forecast_excess=400)
    assert event and event.payload["source"]["retention"]["kept_model_cycles"] == 2
    assert len(provider.rolling) == 2
    assert "bad-prefix-" not in provider.rolling[1].model_dump_json()
    assert state.model_dump_json() == before
    assert [r.model_dump_json().count("Historical tool call") for r in provider.rolling] == [1, 2]
    failed = [
        e
        for e in await loop._event_store.load(state.run_id)
        if e.type == EventType.CONTEXT_COMPACTION_FAILED
    ]
    assert len(failed) == 1 and failed[0].payload["reason"] == "summary_insufficient_reduction"
    assert failed[0].payload["usage"]["input_tokens"] == 100
    assert "replacement" not in failed[0].payload


@pytest.mark.parametrize("valid", [True, False])
async def test_format_correction_preserves_history_and_surfaces_real_error(tmp_path, valid):
    wrong = '{"query":"festival","max_results":10,"context_chars":200}'
    provider = ControlledSummary(
        [wrong, '{"goal":"continue"}' if valid else wrong], [(0,), (1,), (2,)]
    )
    for i in range(3):
        (tmp_path / f"{i}.txt").write_text("q" * 19000)
    _, service, _ = runtime(tmp_path, provider, window=56_000)
    result = await service.start("inspect", model="offline", instructions="")
    first, second = provider.rolling
    assert first.items == second.items and first.instructions == LLMContextCompactor.PROMPT
    assert "schema validation" in second.instructions and wrong not in second.instructions
    assert first.max_output_tokens == second.max_output_tokens
    assert result.state.usage.input_tokens == 200
    assert result.state.usage.output_tokens == 24
    assert reduce_run(result.events).usage == result.state.usage
    if valid:
        assert result.state.output == "done"
        event = next(e for e in result.events if e.type == EventType.CONTEXT_COMPACTED)
        assert event.payload["validation"]["schema_retries"] == 1
    else:
        assert result.events[-1].type == EventType.RUN_FAILED
        assert result.events[-1].payload["reason"] == "summary_invalid_schema"
        assert result.events[-1].payload["retry_count"] == 1
        assert "goal" in result.state.error and "summary_context_window" not in result.state.error
        assert not any(e.type == EventType.CONTEXT_COMPACTED for e in result.events)


async def test_no_range_can_cover_fixed_notice_preserves_all_events(tmp_path):
    provider = Script()
    loop, _, _ = runtime(tmp_path, provider)
    state = await seed_cycles(loop, 4, "text")
    before = state.model_dump_json()
    assert await loop._v2_compact_current(state.run_id, state, forecast_excess=50) is None
    last = (await loop._event_store.load(state.run_id))[-1]
    assert last.payload["reason"] == "summary_insufficient_reduction"
    assert [p["kept_model_cycles"] for p in last.payload["attempts"]] == [3, 2, 1, 0]
    assert not provider.rolling and not provider.digests
    assert state.model_dump_json() == before
