"""Exercise the real masking, model-compactor and recovery paths without network access."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from my_agent.application.service import AgentService
from my_agent.context.budget import ContextBudget
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.compactor import LLMContextCompactor
from my_agent.context.evaluation import measure_context_run
from my_agent.context.tool_summary import PROMPT, ToolSummary, token_count
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.context_recovery import ToolResultRecoveryManifest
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
    batches = ((1,), (2,), (3,), (4,), (5,))

    def __init__(self, failure: str | None = None):
        self.normal: list[ModelRequest] = []
        self.digests: list[ModelRequest] = []
        self.rolling: list[ModelRequest] = []
        self.failure = failure

    def context_budget(self, request: ModelRequest) -> ContextBudget:
        # These fixtures exercise small *main* budgets independently of the
        # rolling-summary reserve. Test the shared-window path separately.
        window = 64_000 if request.instructions == LLMContextCompactor.PROMPT else self.window
        return ContextBudget(window, request.max_output_tokens or 512)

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
        if len(self.normal) <= len(self.batches):
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id=f"read-{i}", name="read_text_file", arguments={"path": f"{i}.txt"}
                    )
                    for i in self.batches[len(self.normal) - 1]
                ]
            )
        return ModelResponse(final_text="done")


async def build(root: Path, provider: Provider, window: int = 11500):
    provider.window = window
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


def files(root: Path, count: int = 5) -> None:
    for i in range(1, count + 1):
        (root / f"{i}.txt").write_text(f"RAW-{i}\n" + "log record\n" * 780, encoding="utf8")


@pytest.mark.parametrize("failure", [None, "offline", "invalid"])
async def test_mask_replay_and_explicit_compaction(tmp_path: Path, failure):
    files(tmp_path)
    provider = Provider(failure)
    # Room for the three protected cycles and two older digests, not four files.
    # Four file metadata groups now travel with each raw or summarized observation.
    loop, store, _ = await build(tmp_path, provider, window=18600)
    try:
        result = await AgentService(loop, store).start(
            "check orders", model="offline", instructions=""
        )
        assert result.state.output == "done", result.state.error
        conversation = result.state.conversation_id
        assert len(provider.normal) == 6
        assert len(provider.digests) == 2
        for i, req in enumerate(provider.normal[1:], 1):
            for j in range(max(1, i - 2), i + 1):
                assert any(
                    item.call_id == f"read-{j}" and f"RAW-{j}" in (item.content or "")
                    for item in req.items
                )
        assert not provider.rolling
        for i, req in enumerate(provider.digests, 1):
            assert not req.tools
            assert req.max_output_tokens == 512
            payload = json.loads(req.items[0].content)
            assert payload["task"] == ["check orders"]
            assert payload["arguments"] == {"path": f"{i}.txt"}
            assert f"RAW-{i}" in payload["output"]
        assert result.state.usage.total_tokens == (0 if failure == "offline" else 2 * 243)
        history = await store.load(result.state.run_id)
        metrics = measure_context_run(history, task_succeeded=True, elapsed_seconds=1)
        assert metrics.summary_model_calls == 2
        assert metrics.input_tokens == (0 if failure == "offline" else 400)
        assert reduce_run(history).usage == result.state.usage
        summaries = [e for e in history if e.type == EventType.TOOL_RESULT_SUMMARY]
        assert [e.payload["call_id"] for e in summaries] == ["read-1", "read-2"]
        assert all(e.payload["prompt_version"] == "tool-result-summary-v2" for e in summaries)
        assert any("RAW-1" in (i.content or "") for i in result.state.items)
        item = next(
            i
            for i in provider.normal[-1].items
            if i.kind == "tool_result" and i.call_id == "read-1"
        )
        meta = decode_tool_result(item.content)
        assert meta["old_tool_result_cleared"] and meta["recoverable"]
        saved_text = (tmp_path / "1.txt").read_bytes().decode("utf8")
        assert meta["source_file"] == {
            "path": "1.txt",
            "total_lines": 781,
            "total_chars": len(saved_text),
        }
        assert meta["range_in_source_file"] == {
            "start_line": 1,
            "end_line": 781,
            "has_more": False,
            "next_start_line": None,
            "returned_chars": len(saved_text),
        }
        saved = meta["saved_result"]
        assert meta["range_in_saved_result"] == meta["range_in_source_file"]
        assert saved["total_lines"] == 781
        assert saved["total_chars"] == len(saved_text)
        assert {"total_lines", "total_chars", "total_bytes_in_event", "result_ref"}.isdisjoint(meta)
        assert "tool_result_read" in meta["guidance"] and "tool_result_search" in meta["guidance"]
        assert "start at 1 within the saved result" in meta["guidance"]
        assert "rerun" not in meta["guidance"].lower()
        assert "RAW-1" not in item.content and "private upstream text" not in item.content
        if failure:
            assert "summary" not in meta and "description" not in meta
            assert "summary" not in meta["guidance"].lower()
        else:
            assert meta["current_context_view"] == "summarized"
            assert "delivery" not in meta
            assert token_count(meta["description"]) <= 64 and token_count(meta["summary"]) <= 192
            assert "Summary may omit or misstate details" in meta["guidance"]
            assert "Verify exact facts against the original" in meta["guidance"]
    finally:
        await store.close()
    # Reopen with ample room for the raw files. Rolling compaction must still
    # prefer previously generated digests, never re-generate or rerun a tool.
    (tmp_path / "1.txt").write_text("CHANGED", encoding="utf8")
    restarted = Provider()
    loop, store, results = await build(tmp_path, restarted, window=64000)
    try:
        events = [e async for e in loop.compact(conversation)]
        assert not restarted.normal
        # The first two already had a summary attempt. Only previously protected
        # results 3..5 need an index digest, even after the database is reopened.
        backfills = [e for e in events if e.type == EventType.TOOL_RESULT_SUMMARY]
        assert [e.payload["call_id"] for e in backfills] == ["read-3", "read-4", "read-5"]
        assert len(restarted.digests) == 3
        assert len(restarted.rolling) == 1
        body = restarted.rolling[0].model_dump_json()
        if not failure:
            assert "RAW-1" not in body and "RAW-2" not in body
            assert all(f"RAW-{i}" in body for i in (3, 4, 5))
            assert "timeout" in body and "日志" in body
        event = next(e for e in events if e.type == EventType.CONVERSATION_CONTEXT_COMPACTED)
        entries = event.payload["recovery_manifest"]["entries"]
        assert saved["ref"] in {e["result_ref"] for e in entries}
        assert {e["call_id"] for e in entries if e["summary"]} == {
            f"read-{i}" for i in range(3 if failure else 1, 6)
        }
        assert all("CHANGED" not in req.items[0].content for req in restarted.digests)
        # With a cold digest cache the manifest alone can supply past successful digests.
        manifest = ToolResultRecoveryManifest.model_validate(event.payload["recovery_manifest"])
        manifest.entries = [entry for entry in manifest.entries if entry.summary]
        await loop._complete_recovery_index(manifest, {}, None)
        assert len(restarted.digests) == 3
        if not failure:
            assert entries[0]["summary"] == meta["summary"]
            assert entries[0]["description"] == meta["description"]
        context = ToolExecutionContext(run_id=result.state.run_id, workspace=tmp_path)
        page = await ReadToolResultTool(results, store).execute(
            {"ref": saved["ref"], "limit": 1}, context
        )
        assert "RAW-1" in page["content"]
        assert page["saved_result"] == saved
        assert page["range_in_saved_result"]["end_line"] == 1
        hits = await SearchToolResultTool(results, store).execute(
            {"ref": saved["ref"], "query": "RAW-1"}, context
        )
        assert hits["matches"]
        validate_conversation_events(await store.load_conversation(conversation))
    finally:
        await store.close()


@pytest.mark.parametrize("window", [17000, 18000])
async def test_file_recovery_at_tight_windows(tmp_path, window):
    """An earlier rollover must preserve both the budget and all removed sources."""
    files(tmp_path)
    provider = Provider()
    loop, store, _ = await build(tmp_path, provider, window=window)
    try:
        result = await AgentService(loop, store).start(
            "check orders", model="offline", instructions=""
        )
        assert result.state.output == "done", result.state.error
        for request in provider.normal:
            assert loop._token_estimator.estimate_request(request) <= window - 512 - 2048
        visible = provider.normal[-1].model_dump_json()
        assert "RAW-5" in visible
        for i in range(1, 6):
            assert f"RAW-{i}" in visible or f"/read-{i}" in visible
        validate_conversation_events(await store.load_conversation(result.state.conversation_id))
    finally:
        await store.close()


async def test_current_compaction_reuses_summaries(tmp_path):
    files(tmp_path)
    provider = Provider()
    loop, store, _ = await build(tmp_path, provider, window=17600)
    try:
        async for e in loop.start("check orders", model="offline", instructions=""):
            if e.type == EventType.TOOL_RESULT_SUMMARY and e.payload["call_id"] == "read-2":
                state = reduce_run(await store.load(e.run_id))
                event = await loop._v2_compact_current(e.run_id, state)
                assert event.type == EventType.CONTEXT_COMPACTED
                break
        assert len(provider.rolling) == 1
        body = provider.rolling[0].model_dump_json()
        # The two cached digests alone cannot pay for a 2K recovery notice.
        assert "timeout" in body and "RAW-1" not in body and "RAW-2" not in body
        assert "RAW-3" in body and "RAW-4" not in body
        assert len(provider.digests) == 3
        assert [p["call_id"] for p in event.payload["recovery_manifest"]["entries"]] == [
            "read-1",
            "read-2",
            "read-3",
        ]
    finally:
        await store.close()


@pytest.mark.parametrize("window", [20100, 20800, 21500])
async def test_three_batches_include_all_parallel_calls_after_rolling(tmp_path: Path, window: int):
    files(tmp_path, count=6)
    provider = Provider()
    provider.batches = ((1,), (2,), (3, 4), (5,), (6,))
    # The smaller budget can force the two-call batch into the recovery index.
    # With a smaller configured notice we can preserve the whole parallel batch.
    loop, store, _ = await build(tmp_path, provider, window=window)
    if window == 21500:
        loop._options = replace(loop._options, context_recovery_index_max_tokens=960)
    try:
        result = await AgentService(loop, store).start(
            "check orders", model="offline", instructions=""
        )
        assert result.state.output == "done", result.state.error
        compacted = [e for e in result.events if e.type == EventType.CONTEXT_COMPACTED]
        if window < 21500:
            assert compacted
            for request in provider.normal:
                assert loop._token_estimator.estimate_request(request) <= window - 512 - 2048
            for event in compacted:
                refs = {e["call_id"] for e in event.payload["recovery_manifest"]["entries"]}
                assert ("read-3" in refs) == ("read-4" in refs)
            for i in (5, 6):
                assert any(
                    item.call_id == f"read-{i}" and f"RAW-{i}" in (item.content or "")
                    for item in provider.normal[-1].items
                )
            return
        assert len(compacted) == 1
        assert compacted[0].payload["source"]["retention"]["kept_model_cycles"] == 3
        assert {e["call_id"] for e in compacted[0].payload["recovery_manifest"]["entries"]} == {
            "read-1",
            "read-2",
        }
        assert [
            e.payload["call_id"] for e in result.events if e.type == EventType.TOOL_RESULT_SUMMARY
        ] == ["read-1", "read-2"]
        tail = provider.normal[-1].items
        for i in (3, 4, 5, 6):
            call, output = [item for item in tail if item.call_id == f"read-{i}"]
            assert call.kind == "tool_call" and call.arguments == {"path": f"{i}.txt"}
            assert output.kind == "tool_result" and f"RAW-{i}" in output.content
    finally:
        await store.close()


@pytest.mark.parametrize(("window", "kept"), [(11500, 1), (14000, 1), (15100, 2)])
async def test_rolling_keeps_as_many_complete_batches_as_fit(tmp_path: Path, window, kept):
    files(tmp_path)
    if window == 11500:
        # A tiny first cycle cannot free enough room even if removed in full.
        (tmp_path / "1.txt").write_text("short", encoding="utf8")
    provider = Provider()
    provider.batches = ((1,), (2,), (3,))
    loop, store, _ = await build(tmp_path, provider, window=window)
    try:
        result = await AgentService(loop, store).start(
            "check orders", model="offline", instructions=""
        )
        assert result.state.output == "done", result.state.error
        assert len(provider.digests) == 3 - kept
        assert [
            e.payload["call_id"] for e in result.events if e.type == EventType.TOOL_RESULT_SUMMARY
        ] == [f"read-{i}" for i in range(1, 4 - kept)]
        assert len(provider.rolling) == 1
        compacted = next(e for e in result.events if e.type == EventType.CONTEXT_COMPACTED)
        assert compacted.payload["source"]["retention"]["kept_model_cycles"] == kept
        for i in range(4 - kept, 4):
            assert f"RAW-{i}" in provider.normal[-1].model_dump_json()
        assert {e["call_id"] for e in compacted.payload["recovery_manifest"]["entries"]} == {
            f"read-{i}" for i in range(1, 4 - kept)
        }
    finally:
        await store.close()


async def test_parallel_batch_compressed_together_keeps_both_originals(tmp_path: Path):
    class BatchProvider(Provider):
        async def generate(self, request: ModelRequest) -> ModelResponse:
            if not request.tools:
                return await super().generate(request)
            self.normal.append(request)
            if len(self.normal) == 1:
                return ModelResponse(
                    tool_calls=[
                        ToolCall(
                            call_id=f"file-{i}",
                            name="read_text_file",
                            arguments={"path": f"{i}.txt"},
                        )
                        for i in (1, 2)
                    ]
                )
            return ModelResponse(final_text="done")

    files(tmp_path)
    provider = BatchProvider()
    loop, store, results = await build(tmp_path, provider)
    try:
        result = await AgentService(loop, store).start(
            "check orders", model="offline", instructions=""
        )
        assert result.state.output == "done", result.state.error
        assert len(provider.digests) == 2
        assert len(provider.rolling) == 1
        assert "RAW-1" in provider.rolling[0].model_dump_json()
        assert "RAW-2" in provider.rolling[0].model_dump_json()
        event = next(e for e in result.events if e.type == EventType.CONTEXT_COMPACTED)
        assert event.payload["source"]["retention"]["kept_model_cycles"] == 0
        assert event.payload["recovery"]["ref"] in provider.normal[-1].model_dump_json()
        entries = event.payload["recovery_manifest"]["entries"]
        assert {e["call_id"] for e in entries} == {"file-1", "file-2"}
        context = ToolExecutionContext(run_id=result.state.run_id, workspace=tmp_path)
        for entry in entries:
            i = entry["call_id"][-1]
            (tmp_path / f"{i}.txt").write_text("CHANGED", encoding="utf8")
            ref = entry["result_ref"]
            page = await ReadToolResultTool(results, store).execute(
                {"ref": ref, "limit": 1}, context
            )
            assert f"RAW-{i}" in page["content"]
            hits = await SearchToolResultTool(results, store).execute(
                {"ref": ref, "query": f"RAW-{i}"}, context
            )
            assert hits["matches"]
        validate_conversation_events(await store.load_conversation(result.state.conversation_id))
    finally:
        await store.close()


@pytest.mark.parametrize("large", [False, True])
async def test_small_results_only_summarized_for_recovery_index(tmp_path, large):
    files(tmp_path)
    provider = Provider()
    loop, store, _ = await build(tmp_path, provider, window=64000 if large else 17000)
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
            assert len(provider.digests) == 3
            assert "1.txt" not in provider.digests[0].items[0].content
            ids = [
                e.payload["call_id"]
                for e in result.events
                if e.type == EventType.TOOL_RESULT_SUMMARY
            ]
            assert sorted(ids) == ["read-1", "read-2", "read-3"]
    finally:
        await store.close()


async def test_failed_index_backfill_preserves_original_and_does_not_retry(tmp_path: Path):
    files(tmp_path)
    provider = Provider("invalid")
    provider.batches = ((1,), (2,), (3,))
    loop, store, results = await build(tmp_path, provider, window=15100)
    try:
        result = await AgentService(loop, store).start(
            "check orders", model="offline", instructions=""
        )
        assert result.state.output == "done"
        [event] = [e for e in result.events if e.type == EventType.CONTEXT_COMPACTED]
        [failure] = [e for e in result.events if e.type == EventType.TOOL_RESULT_SUMMARY]
        assert failure.payload["digest"] is None
        assert failure.payload["error_type"] == "ValidationError"
        manifest = ToolResultRecoveryManifest.model_validate(event.payload["recovery_manifest"])
        [entry] = manifest.entries
        assert entry.description is None and entry.summary is None
        assert len(provider.digests) == 1
        ctx = ToolExecutionContext(run_id=result.state.run_id, workspace=tmp_path)
        reader = ReadToolResultTool(results, store)
        row = json.loads((await reader.execute({"ref": manifest.ref}, ctx))["content"])
        assert row["summary_available"] is False
        data = await reader.execute({"ref": row["result_ref"], "limit": 1}, ctx)
        assert "RAW-1" in data["content"]
        previous = {(entry.source_run_id, entry.call_id): None}
        await loop._complete_recovery_index(manifest, previous, None)
        assert len(provider.digests) == 1
    finally:
        await store.close()
