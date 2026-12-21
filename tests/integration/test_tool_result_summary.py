"""Exercise the real masking, model-compactor and recovery paths without network access."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.compactor import LLMContextCompactor
from my_agent.context.evaluation import measure_context_run
from my_agent.context.tool_summary import PROMPT, ToolSummary, token_count
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, TokenUsage, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.invariants import validate_conversation_events
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.builtin.files import ReadTextFileTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


@pytest.mark.parametrize("word", [" summary", "版本编号", " 🧪", "e\u0301"])
def test_independent_limits_on_decoded_text(word):
    digest = ToolSummary(description=word * 400, summary=word * 400)
    assert 55 <= token_count(digest.description) <= 64
    assert 182 <= token_count(digest.summary) <= 192
    assert "�" not in digest.model_dump_json()
    assert ToolSummary.model_validate_json(digest.model_dump_json()) == digest
    assert ToolSummary(description="log", summary=word * 400).description == "log"
    assert ToolSummary(description=word * 400, summary="ok").summary == "ok"
    with pytest.raises(ValidationError):
        ToolSummary(description=" ", summary="ok")
    with pytest.raises(ValidationError):
        ToolSummary(description="log", summary="ok", result_ref="spoof")


class Provider:
    name = "offline"

    def __init__(self, failure=None):
        self.normal = []
        self.digests = []
        self.rolling = []
        self.failure = failure

    async def generate(self, request: ModelRequest) -> ModelResponse:
        if request.instructions == PROMPT:
            self.digests.append(request)
            if self.failure == "offline":
                raise RuntimeError("private upstream text")
            return ModelResponse(
                final_text="bad"
                if self.failure
                else json.dumps({"description": "日志 " * 150, "summary": "timeout " * 300}),
                usage=TokenUsage(input_tokens=200, output_tokens=43),
            )
        if request.instructions == LLMContextCompactor.PROMPT:
            self.rolling.append(request)
            return ModelResponse(final_text='{"goal":"check orders"}')
        self.normal.append(request)
        if len(self.normal) <= 3:
            i = len(self.normal)
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id=f"read-{i}", name="read_text_file", arguments={"path": f"{i}.txt"}
                    )
                ]
            )
        return ModelResponse(final_text="done")


async def build(root, provider, window=8192):
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{(root / 'test.db').as_posix()}")
    await store.initialize()
    results = LocalToolResultStore(root / "saved")
    registry = ToolRegistry(
        [
            ReadTextFileTool(),
            ReadToolResultTool(results, store),
            SearchToolResultTool(results, store),
        ]
    )
    loop = AgentLoop(
        provider=provider,
        registry=registry,
        executor=DefaultToolExecutor(registry),
        event_store=store,
        policy=DefaultPolicyEngine(),
        context_builder=DefaultContextBuilder(),
        context_compactor=LLMContextCompactor(provider, "offline", max_output_tokens=512),
        options=RunOptions(
            workspace=root, model_context_window_tokens=window, max_output_tokens_per_call=512
        ),
    )
    return loop, store, results


def files(root):
    for i in range(1, 4):
        (root / f"{i}.txt").write_text(f"RAW-{i}\n" + "log record\n" * 780, encoding="utf8")


@pytest.mark.parametrize("failure", [None, "offline", "invalid"])
async def test_mask_replay_and_explicit_compaction(tmp_path: Path, failure):
    files(tmp_path)
    provider = Provider(failure)
    loop, store, _ = await build(tmp_path, provider)
    try:
        result = await AgentService(loop, store).start(
            "check orders", model="offline", instructions=""
        )
        assert result.state.output == "done", result.state.error
        conversation = result.state.conversation_id
        assert len(provider.normal) == 4
        assert len(provider.digests) == 3
        assert not provider.rolling
        for i, req in enumerate(provider.digests, 1):
            assert not req.tools
            assert req.max_output_tokens == 512
            payload = json.loads(req.items[0].content)
            assert payload["task"] == ["check orders"]
            assert payload["arguments"] == {"path": f"{i}.txt"}
            assert f"RAW-{i}" in payload["output"]
        assert result.state.usage.total_tokens == (0 if failure == "offline" else 3 * 243)
        history = await store.load(result.state.run_id)
        metrics = measure_context_run(history, task_succeeded=True, elapsed_seconds=1)
        assert metrics.summary_model_calls == 3
        assert metrics.input_tokens == (0 if failure == "offline" else 600)
        assert reduce_run(history).usage == result.state.usage
        assert len([e for e in history if e.type == EventType.TOOL_RESULT_SUMMARY]) == 3
        assert any("RAW-1" in (i.content or "") for i in result.state.items)
        item = next(
            i
            for i in provider.normal[-1].items
            if i.kind == "tool_result" and i.call_id == "read-1"
        )
        meta = decode_tool_result(item.content)
        assert meta["old_tool_result_cleared"] and meta["recoverable"]
        assert meta["source"]["path"] == "1.txt"
        assert "tool_result_read" in meta["guidance"] and "tool_result_search" in meta["guidance"]
        assert "Rerun only for current state." in meta["guidance"]
        assert "RAW-1" not in item.content and "private upstream text" not in item.content
        if failure:
            assert "summary" not in meta and "description" not in meta
        else:
            assert meta["delivery"] == "summarized"
            assert token_count(meta["description"]) <= 64 and token_count(meta["summary"]) <= 192
            assert "Summary is for reference only." in meta["guidance"]
    finally:
        await store.close()
    # Reopen with ample room for the raw files. Rolling compaction must still
    # prefer previously generated digests, never re-generate or rerun a tool.
    (tmp_path / "1.txt").write_text("CHANGED", encoding="utf8")
    restarted = Provider()
    loop, store, results = await build(tmp_path, restarted, window=64000)
    try:
        events = [e async for e in loop.compact(conversation)]
        assert not restarted.normal and not restarted.digests
        assert len(restarted.rolling) == 1
        body = restarted.rolling[0].model_dump_json()
        if not failure:
            assert "RAW-" not in body and "timeout" in body and "日志" in body
        event = next(e for e in events if e.type == EventType.CONVERSATION_CONTEXT_COMPACTED)
        entries = event.payload["recovery_manifest"]["entries"]
        assert meta["result_ref"] in {e["result_ref"] for e in entries}
        context = ToolExecutionContext(run_id=result.state.run_id, workspace=tmp_path)
        page = await ReadToolResultTool(results, store).execute(
            {"ref": meta["result_ref"], "limit": 1}, context
        )
        assert "RAW-1" in page["content"]
        hits = await SearchToolResultTool(results, store).execute(
            {"ref": meta["result_ref"], "query": "RAW-1"}, context
        )
        assert hits["matches"]
        validate_conversation_events(await store.load_conversation(conversation))
    finally:
        await store.close()


async def test_current_compaction_reuses_summaries(tmp_path):
    files(tmp_path)
    provider = Provider()
    loop, store, _ = await build(tmp_path, provider)
    try:
        async for e in loop.start("check orders", model="offline", instructions=""):
            if e.type == EventType.TOOL_RESULT_SUMMARY and e.payload["call_id"] == "read-3":
                state = reduce_run(await store.load(e.run_id))
                event = await loop._v2_compact_current(e.run_id, state)
                assert event.type == EventType.CONTEXT_COMPACTED
                break
        assert len(provider.rolling) == 1
        body = provider.rolling[0].model_dump_json()
        assert "timeout" in body and "RAW-" not in body
        assert len(provider.digests) == 3
    finally:
        await store.close()


@pytest.mark.parametrize("large", [False, True])
async def test_no_summaries_without_pressure_or_for_small_results(tmp_path, large):
    files(tmp_path)
    provider = Provider()
    loop, store, _ = await build(tmp_path, provider, window=64000 if large else 8192)
    try:
        if not large:
            (tmp_path / "1.txt").write_text("short", encoding="utf8")
        result = await AgentService(loop, store).start(
            "check orders", model="offline", instructions=""
        )
        assert result.state.output == "done", result.state.error
        if large:
            assert not provider.digests
        else:
            assert len(provider.digests) == 2
            assert all("1.txt" not in req.items[0].content for req in provider.digests)
    finally:
        await store.close()
