"""Recovery pages must stay rooted in the first observation across both summary layers."""

import json
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.compactor import LLMContextCompactor
from my_agent.context.tool_data_boundary import unwrap_tool_data
from my_agent.context.tool_result_recovery import collect_manifest, reference_metadata
from my_agent.context.tool_summary import PROMPT, ToolSummary
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ModelRequest, ModelResponse, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore, agent_events
from my_agent.tools.builtin.files import ReadTextFileTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


class Script:
    name = "offline"

    def __init__(self):
        self.calls = []
        self.requests = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        if request.instructions == PROMPT:
            return ModelResponse(final_text='{"description":"text","summary":"sample"}')
        if request.instructions == LLMContextCompactor.PROMPT:
            # No ref, range or other useful information from the summarizing model.
            return ModelResponse(final_text='{"goal":"continue"}')
        self.requests.append(request)
        if self.calls:
            return ModelResponse(tool_calls=[self.calls.pop(0)])
        return ModelResponse(final_text="done")


async def test_five_pages_then_200_100_50_after_compaction_and_restart(tmp_path: Path):
    lines = [f"{n:04d} " + "x" * 44 + "\n" for n in range(1, 1001)]
    path = tmp_path / "data.txt"
    path.write_bytes("".join(lines).encode())
    url = f"sqlite+aiosqlite:///{(tmp_path / 'data.db').as_posix()}"
    store = SqlAlchemyEventStore(url)
    await store.initialize()
    results = LocalToolResultStore(tmp_path / "saved")
    provider = Script()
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
            workspace=tmp_path, model_context_window_tokens=64000, max_output_tokens_per_call=512
        ),
    )
    service = AgentService(loop, store)
    try:
        provider.calls = [
            ToolCall(call_id="A", name="read_text_file", arguments={"path": path.name})
        ]
        first = await service.start("load", model="offline", instructions="")
        assert first.state.output == "done", first.state.error
        conversation = first.state.conversation_id
        initial = next(i for i in provider.requests[-1].items if i.kind == "tool_result")
        preview = decode_tool_result(unwrap_tool_data(initial.content))
        assert preview["range_in_source_file"] == preview["range_in_saved_result"]
        assert preview["range_in_saved_result"]["returned_chars"] == len(preview["content"])
        saved = preview["saved_result"]
        ref = saved["ref"]
        assert saved == {"ref": ref, "total_lines": 1000, "total_chars": 50000}
        assert ref.endswith("/A")
        path.write_bytes(b"changed\n")
        expected = {}
        ranges = []
        for batch in [[(i, 200) for i in range(1, 1001, 200)], [(451, 100)], [(476, 50)]]:
            provider.calls = [
                ToolCall(
                    call_id=f"p{start}",
                    name="tool_result_read",
                    arguments={"ref": ref, "start_line": start, "limit": count},
                )
                for start, count in batch
            ]
            turn = await service.follow_up(
                conversation, "inspect", model="offline", instructions=""
            )
            assert turn.state.output == "done", turn.state.error
            done = [e for e in turn.events if e.type == EventType.TOOL_COMPLETED]
            assert len(done) == len(batch)
            for event, (start, count) in zip(done, batch, strict=True):
                raw = event.payload["output"]
                expected[str(event.id)] = raw
                call = ToolCall.model_validate(event.payload["call"])
                page = json.loads(raw)
                end = start + count - 1
                assert page["saved_result"] == saved
                assert page["content"] == "".join(lines[start - 1 : end])
                assert page["range_in_source_file"]["start_line"] == start
                assert page["range_in_source_file"]["end_line"] == end
                # A cached tool summary must send the same coordinates to the history model.
                summary = ToolSummary(description="text", summary="sample")
                items = [
                    ModelInputItem.tool_call(call),
                    ModelInputItem.tool_result(call.call_id, call.name, raw),
                ]
                req = loop._v2_compaction_request(
                    items,
                    "offline",
                    event.run_id,
                    {(event.run_id, call.call_id): summary},
                )
                meta = decode_tool_result(unwrap_tool_data(req.items[-1].content))
                assert meta["saved_result"] == saved
                assert meta["range_in_saved_result"] == page["range_in_saved_result"]
                assert page["range_in_saved_result"] == page["range_in_source_file"]
                assert {"read_range", "result_range", "start_line", "end_line"}.isdisjoint(page)
                assert meta["range_in_saved_result"]["start_line"] == start
                assert meta["range_in_saved_result"]["end_line"] == end
                assert meta["range_in_source_file"] == page["range_in_source_file"]
                ranges.append([ref, start, end])
            events = [e async for e in service.stream_compact(conversation)]
            compact = next(e for e in events if e.type == EventType.CONVERSATION_CONTEXT_COMPACTED)
            (entry,) = compact.payload["recovery_manifest"]["entries"]
            assert entry["result_ref"] == ref
            assert entry["read_ranges"] == ranges
            assert len(entry["accesses"]) == len(ranges)
            assert "xxxxxxxx" not in json.dumps(entry)
            previous = entry["accesses"][2 if len(batch) == 5 else -1]
            assert previous["range_in_saved_result"]["start_line"] == (
                401 if len(batch) == 5 else start
            )
            ref = previous["saved_result"]["ref"]
        async with store.engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(agent_events.c.payload).where(agent_events.c.id.in_(expected.keys()))
                )
            ).scalars()
            receipts = list(rows)
            assert len(receipts) == 7
            assert all("_result_slice_v1" in row and "output" not in row for row in receipts)
            assert "xxxxxxxx" not in json.dumps(receipts)
    finally:
        await store.close()

    other = SqlAlchemyEventStore(url)
    try:
        reloaded = await other.load_conversation(conversation)
        assert {
            str(e.id): e.payload["output"] for e in reloaded if str(e.id) in expected
        } == expected
        ctx = ToolExecutionContext(run_id=turn.state.run_id, workspace=tmp_path)
        reader = ReadToolResultTool(results, other)
        replay = await reader.execute({"ref": ref, "start_line": 401, "limit": 200}, ctx)
        assert replay["content"] == "".join(lines[400:600])
        fresh = await ReadTextFileTool().execute({"path": path.name}, ctx)
        assert fresh["content"] == "changed\n"
    finally:
        await other.close()


async def test_partial_file_aliases_search_and_cursor_keep_original_coordinates(tmp_path: Path):
    lines = [f"row {n}\n" for n in range(1, 1025)]
    (tmp_path / "data.txt").write_bytes("".join(lines).encode())
    events = InMemoryEventStore()
    run = uuid4()
    ctx = ToolExecutionContext(workspace=tmp_path, run_id=run)
    saved = LocalToolResultStore(tmp_path / "saved")
    reader = ReadToolResultTool(saved, events)
    searcher = SearchToolResultTool(saved, events)
    executor = DefaultToolExecutor(ToolRegistry([ReadTextFileTool(), reader, searcher]))
    base = f"tool-event://{run}/"
    items = []

    async def perform(cid, name, **args):
        call = ToolCall(call_id=cid, name=name, arguments=args)
        raw = await executor.execute(call, ctx)
        await events.append(
            run,
            EventType.TOOL_COMPLETED,
            {
                "call": call.model_dump(mode="json"),
                "output": raw,
                "output_format": "complete-v1",
            },
        )
        assert (await events.load_latest(run)).payload["output"] == raw
        items.append(ModelInputItem.tool_result(cid, name, raw))
        return json.loads(raw)

    a = await perform("A", "read_text_file", path="data.txt", start_line=300, line_count=200)
    (tmp_path / "data.txt").unlink()
    b = await perform("B", "tool_result_read", ref=base + "A", start_line=27, limit=100)
    c = await perform("C", "tool_result_read", ref=base + "B", start_line=52, limit=50)
    d = await perform("D", "tool_result_search", ref=base + "C", query="row 326")
    e = await perform("E", "tool_result_read", ref=base + "D", cursor=c["next_cursor"], limit=1)
    assert all(page["saved_result"]["ref"] == base + "A" for page in [b, c, e])
    assert d["ref"] == base + "A"
    numbered = [f"{i}: {line}" for i, line in enumerate(lines, 1)]
    assert b["content"] == "".join(numbered[325:425])
    assert b["saved_result"]["total_chars"] == len("".join(numbered[299:499]))
    assert b["source_file"]["total_chars"] == len("".join(lines))
    for page, start, end in [(a, 1, 200), (b, 27, 126), (c, 52, 101)]:
        assert page["saved_result"] == a["saved_result"]
        source, saved_span = page["range_in_source_file"], page["range_in_saved_result"]
        assert (source["start_line"], source["end_line"]) == (start + 299, end + 299)
        assert (saved_span["start_line"], saved_span["end_line"]) == (start, end)
        assert source["returned_chars"] == saved_span["returned_chars"] == len(page["content"])
        assert source["has_more"]
        assert saved_span["has_more"] == (end < 200)
    assert b["range_in_source_file"]["start_line"] == 326
    assert c["content"] == "".join(numbered[350:400])
    assert e["content"] == numbered[400]
    assert d["matches"][0]["line"] == 27
    assert d["matches"][0]["source_line"] == 326
    assert c["source_file"]["total_lines"] == 1024
    assert c["saved_result"]["total_lines"] == 200
    manifest = await collect_manifest(items, run, events.load)
    (entry,) = manifest.entries
    assert entry.result_ref == base + "A"
    assert len(entry.accesses) == 4
    assert entry.accesses[-1]["range_in_saved_result"]["cursor"] == c["next_cursor"]
    assert entry.accesses[2]["search"]["query"] == "row 326"
    assert entry.accesses[2]["hits"][0]["source_line"] == 326
    assert all(ref == base + "A" for ref, _, _ in entry.read_ranges)


async def test_split_line_survives_summary_and_read_of_a_read(tmp_path: Path):
    run = uuid4()
    events = InMemoryEventStore()
    base = f"tool-event://{run}/"
    text = "abcdefghijk" * 3
    await events.append(
        run, EventType.TOOL_COMPLETED, {"call": {"call_id": "A", "name": "echo"}, "output": text}
    )
    ctx = ToolExecutionContext(
        run_id=run, workspace=tmp_path, result_output_fits=lambda page: len(page["content"]) <= 11
    )
    reader = ReadToolResultTool(LocalToolResultStore(tmp_path / "saved"), events)
    args = {"ref": base + "A"}
    pieces = []
    for cid in ("B", "C", "D"):
        page = await reader.execute(args, ctx)
        raw = json.dumps(page, ensure_ascii=False)
        call = ToolCall(call_id=cid, name=reader.spec.name, arguments=args)
        await events.append(
            run, EventType.TOOL_COMPLETED, {"call": call.model_dump(mode="json"), "output": raw}
        )
        assert (await events.load_latest(run)).payload["output"] == raw
        pieces.append(page["content"])
        meta = reference_metadata(raw, args)
        span = meta["range_in_saved_result"]
        assert meta["saved_result"]["ref"] == base + "A"
        assert span["start_line"] == span["end_line"] == 1
        if cid != "B":
            assert span["partial_start_line"] and span["cursor"] == args["cursor"]
        if cid != "D":
            args = {"ref": base + cid, "cursor": span["next_cursor"]}
    assert "".join(pieces) == text


async def test_ordinary_ref_fields_and_failed_reads_do_not_redirect(tmp_path: Path):
    run = uuid4()
    events = InMemoryEventStore()
    base = f"tool-event://{run}/"
    ctx = ToolExecutionContext(run_id=run, workspace=tmp_path)
    reader = ReadToolResultTool(LocalToolResultStore(tmp_path / "saved"), events)
    for cid, name, kind in [
        ("A", "echo", EventType.TOOL_COMPLETED),
        ("B", "tool_result_read", EventType.TOOL_FAILED),
    ]:
        target = base + "missing"
        call = ToolCall(call_id=cid, name=name, arguments={"ref": target})
        raw = json.dumps({"ref": target, "content": "own evidence"})
        await events.append(run, kind, {"call": call.model_dump(mode="json"), "output": raw})
        page = await reader.execute({"ref": base + cid}, ctx)
        assert page["ref"] == base + cid
        assert "own evidence" in page["content"]
        item = ModelInputItem.tool_result(cid, name, raw, is_error=kind == EventType.TOOL_FAILED)
        index = await collect_manifest([item], run, events.load)
        assert index.entries[0].result_ref == base + cid
