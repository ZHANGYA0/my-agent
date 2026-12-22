from __future__ import annotations

import base64
import json
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.files import ReadTextFileTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.builtin.workspace import SearchWorkspaceTextTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


@pytest.mark.asyncio
async def test_event_result_can_be_read_and_searched_in_follow_up(tmp_path: Path) -> None:
    events = InMemoryEventStore()
    results = LocalToolResultStore(tmp_path / "results")
    source_run = uuid4()
    next_run = uuid4()
    start = {
        "input": "question",
        "model": "test",
        "instructions": "safe",
        "workspace_path": str(tmp_path),
        "workspace_key": "same-workspace",
        "workspace_root": str(tmp_path),
    }
    await events.append(source_run, EventType.RUN_STARTED, start, conversation_id=source_run)
    await events.append(
        source_run,
        EventType.TOOL_COMPLETED,
        {
            "call": {"call_id": "call-1", "name": "run_command", "arguments": {}},
            "output": "prefix\nERROR-AT-TAIL\n",
        },
        conversation_id=source_run,
    )
    stored = await results.save_text(source_run, "call-2", "external-original")
    await events.append(
        source_run,
        EventType.TOOL_COMPLETED,
        {
            "call": {"call_id": "call-2", "name": "run_command", "arguments": {}},
            "output": '{"stdout_ref":"' + stored.ref + '"}',
        },
        conversation_id=source_run,
    )
    await events.append(
        next_run,
        EventType.RUN_STARTED,
        start,
        conversation_id=source_run,
        parent_run_id=source_run,
    )
    context = ToolExecutionContext(run_id=next_run, workspace=tmp_path)
    ref = f"tool-event://{source_run}/call-1"

    reader = ReadToolResultTool(results, events)
    tail = await reader.execute({"ref": ref, "tail_bytes": 20}, context)
    assert tail["content"].endswith("ERROR-AT-TAIL\n")
    searcher = SearchToolResultTool(results, events)
    found = await searcher.execute({"ref": ref, "query": "ERROR"}, context)
    assert found["matches"][0]["offset_bytes"] == 7

    first_hit = await searcher.execute({"ref": ref, "query": "R", "max_matches": 1}, context)
    assert first_hit["next_cursor"] is not None
    next_hit = await searcher.execute(
        {"ref": ref, "query": "R", "cursor": first_hit["next_cursor"]},
        context,
    )
    assert next_hit["matches"][0]["offset_bytes"] > first_hit["matches"][0]["offset_bytes"]

    alias_hit = await searcher.execute({"ref": ref, "query": "R", "max_results": 1}, context)
    assert len(alias_hit["matches"]) == 1
    assert "max_results" in searcher.spec.input_schema["properties"]

    outside = await reader.execute({"ref": stored.ref, "offset_bytes": 0}, context)
    assert outside["content"] == "external-original"


@pytest.mark.asyncio
async def test_result_reference_rejects_other_conversation(tmp_path: Path) -> None:
    events = InMemoryEventStore()
    results = LocalToolResultStore(tmp_path / "results")
    foreign_run = uuid4()
    current_run = uuid4()
    start = {"input": "question", "model": "test", "instructions": "safe"}
    await events.append(foreign_run, EventType.RUN_STARTED, start, conversation_id=foreign_run)
    await events.append(current_run, EventType.RUN_STARTED, start, conversation_id=current_run)
    stored = await results.save_text(foreign_run, "call", "secret")
    reader = ReadToolResultTool(results, events)
    with pytest.raises(PermissionError):
        await reader.execute(
            {"ref": stored.ref}, ToolExecutionContext(run_id=current_run, workspace=tmp_path)
        )
    forged = f"tool-result://{current_run}/{stored.sha256}"
    with pytest.raises(PermissionError, match="not owned"):
        await reader.execute(
            {"ref": forged}, ToolExecutionContext(run_id=current_run, workspace=tmp_path)
        )


@pytest.mark.asyncio
async def test_result_search_can_include_surrounding_heading(tmp_path: Path) -> None:
    events = InMemoryEventStore()
    results = LocalToolResultStore(tmp_path / "results")
    run_id = uuid4()
    await events.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "question", "model": "test", "instructions": "safe"},
    )
    stored = await results.save_text(
        run_id, "call", "ARTICLE VII" + " " * 150 + "Rule 701. Lay Witnesses"
    )
    await events.append(
        run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": {"call_id": "call", "name": "run_command", "arguments": {}},
            "output": '{"stdout_ref":"' + stored.ref + '"}',
        },
    )
    searcher = SearchToolResultTool(results, events)
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)

    narrow = await searcher.execute(
        {"ref": stored.ref, "query": "Witnesses", "context_bytes": 40}, context
    )
    wide = await searcher.execute(
        {"ref": stored.ref, "query": "Witnesses", "context_bytes": 200}, context
    )
    assert "ARTICLE VII" not in narrow["matches"][0]["context"]
    assert "ARTICLE VII" in wide["matches"][0]["context"]


@pytest.mark.asyncio
async def test_result_search_ignores_ascii_case_unless_requested(tmp_path: Path) -> None:
    events = InMemoryEventStore()
    results = LocalToolResultStore(tmp_path / "results")
    run_id = uuid4()
    await events.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "question", "model": "test", "instructions": "safe"},
    )
    stored = await results.save_text(run_id, "call", "ARTICLE VII: Lay Witnesses")
    await events.append(
        run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": {"call_id": "call", "name": "run_command", "arguments": {}},
            "output": '{"stdout_ref":"' + stored.ref + '"}',
        },
    )
    searcher = SearchToolResultTool(results, events)
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)

    found = await searcher.execute({"ref": stored.ref, "query": "WITNESSES"}, context)
    exact = await searcher.execute(
        {"ref": stored.ref, "query": "WITNESSES", "case_sensitive": True}, context
    )
    assert found["matches"][0]["context"] == "ARTICLE VII: Lay Witnesses"
    assert exact["matches"] == []


@pytest.mark.asyncio
async def test_result_read_preserves_split_utf8_bytes_and_search_offsets(tmp_path: Path) -> None:
    events = InMemoryEventStore()
    results = LocalToolResultStore(tmp_path / "results")
    run_id = uuid4()
    content = ("a" * 32_767) + "中needle"
    stored = await results.save_text(run_id, "call", content)
    await events.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "question", "model": "test", "instructions": "safe"},
    )
    await events.append(
        run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": {"call_id": "call", "name": "run_command", "arguments": {}},
            "output": '{"stdout_ref":"' + stored.ref + '"}',
        },
    )
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)
    split = await ReadToolResultTool(results, events).execute(
        {"ref": stored.ref, "offset_bytes": 32_768, "limit_bytes": 1}, context
    )
    assert split["content"] == "�"
    assert base64.b64decode(split["content_base64"]) == "中".encode()[1:2]
    searcher = SearchToolResultTool(results, events)
    first = await searcher.execute(
        {"ref": stored.ref, "query": "中needle", "max_scan_bytes": 32_768}, context
    )
    assert first["matches"] == []
    assert first["next_offset_bytes"] is not None
    found = await searcher.execute(
        {"ref": stored.ref, "query": "中needle", "offset_bytes": first["next_offset_bytes"]},
        context,
    )
    assert found["matches"][0]["offset_bytes"] == 32_767


@pytest.mark.asyncio
async def test_workspace_search_results_can_be_paged(tmp_path: Path) -> None:
    (tmp_path / "sample.txt").write_text("hit one\nhit two\nhit three\n", encoding="utf-8")
    tool = SearchWorkspaceTextTool()
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    first = await tool.execute({"query": "hit", "max_results": 2}, context)
    assert first["next_offset_results"] == 2
    second = await tool.execute({"query": "hit", "max_results": 2, "offset_results": 2}, context)
    assert [item["line"] for item in second["matches"]] == [3]
    assert second["next_offset_results"] is None


@pytest.mark.asyncio
async def test_file_reader_can_select_line_range(tmp_path: Path) -> None:
    text = "".join(f"line {number}\n" for number in range(1, 301))
    (tmp_path / "lines.txt").write_bytes(text.encode())
    expected = "".join(f"{i}: line {i}\n" for i in range(200, 261))
    page = await ReadTextFileTool().execute(
        {"path": "lines.txt", "start_line": 200, "line_count": 61},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert page == {
        "source_file": {"path": "lines.txt", "total_lines": 300, "total_chars": len(text)},
        "range_in_source_file": {
            "start_line": 200,
            "end_line": 260,
            "has_more": True,
            "next_start_line": 261,
            "returned_chars": len(expected),
        },
        "content": expected,
    }


@pytest.mark.asyncio
async def test_read_file_range_and_literal_file_reach_model(tmp_path: Path) -> None:
    raw = '{"start_line": 2, "content": "原始文件"}'
    (tmp_path / "file.txt").write_text(raw, encoding="utf-8")
    tool = ReadTextFileTool()
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    items: list[ModelInputItem] = []
    for cid, extra in (("whole", {}), ("range", {"line_count": 1})):
        call = ToolCall(call_id=cid, name=tool.spec.name, arguments={"path": "file.txt", **extra})
        result = await executor.execute(call, context)
        items.extend(
            [ModelInputItem.tool_call(call), ModelInputItem.tool_result(cid, call.name, result)]
        )
    shown = [
        project_tool_result(item, context.run_id, tool.spec, HeuristicTokenEstimator())
        for item in items
    ]
    whole = decode_tool_result(shown[1].content or "")
    assert whole["content"] == raw
    assert whole["source_file"]["total_lines"] == 1
    assert (
        whole["range_in_source_file"]["start_line"]
        == whole["range_in_source_file"]["end_line"]
        == 1
    )
    page = decode_tool_result(shown[3].content or "")
    assert page == json.loads(items[3].content or "")
    assert page["content"] == f"1: {raw}"
    assert page["source_file"]["total_lines"] == 1
    assert (
        page["range_in_source_file"]["start_line"] == page["range_in_source_file"]["end_line"] == 1
    )
    assert (
        not page["range_in_source_file"]["has_more"]
        and page["range_in_source_file"]["next_start_line"] is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("text", "start", "total"), [("", 1, 0), ("one\ntwo\n", 3, 2)])
async def test_read_file_empty_range(tmp_path: Path, text: str, start: int, total: int) -> None:
    (tmp_path / "file.txt").write_bytes(text.encode())
    page = await ReadTextFileTool().execute(
        {"path": "file.txt", "start_line": start},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert page == {
        "content": "",
        "source_file": {"path": "file.txt", "total_lines": total, "total_chars": len(text)},
        "range_in_source_file": {
            "start_line": None,
            "end_line": None,
            "returned_chars": 0,
            "has_more": False,
            "next_start_line": None,
        },
    }


@pytest.mark.asyncio
async def test_file_range_fields_are_identical_for_both_modes(tmp_path: Path) -> None:
    text = "".join(f"第{i}行\r\n" for i in range(1, 1076))
    (tmp_path / "file.txt").write_bytes(text.encode("utf8"))
    ctx = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = ReadTextFileTool()
    whole = await tool.execute({"path": "file.txt"}, ctx)
    assert whole == {
        "source_file": {"path": "file.txt", "total_lines": 1075, "total_chars": len(text)},
        "range_in_source_file": {
            "start_line": 1,
            "end_line": 1075,
            "returned_chars": len(text),
            "has_more": False,
            "next_start_line": None,
        },
        "content": text,
    }
    assert set(tool.spec.output_schema["required"]) == set(whole)
    args = {"path": "file.txt", "line_count": 200}
    first = await tool.execute(args, ctx)
    assert first.keys() == whole.keys()
    assert first["source_file"] == whole["source_file"]
    assert (
        first["range_in_source_file"]["start_line"],
        first["range_in_source_file"]["end_line"],
    ) == (1, 200)
    assert (
        first["range_in_source_file"]["has_more"]
        and first["range_in_source_file"]["next_start_line"] == 201
    )
    second = await tool.execute(
        {**args, "start_line": first["range_in_source_file"]["next_start_line"]}, ctx
    )
    assert second.keys() == whole.keys()
    for result in (first, second):
        assert result["source_file"] == whole["source_file"]
        assert result["range_in_source_file"].keys() == whole["range_in_source_file"].keys()
        assert result["range_in_source_file"]["returned_chars"] == len(result["content"])
    assert (
        second["range_in_source_file"]["start_line"],
        second["range_in_source_file"]["end_line"],
    ) == (201, 400)
    assert "207: 第207行\n" in second["content"]


@pytest.mark.asyncio
async def test_large_file_preview_keeps_line_totals_and_exact_recovery(tmp_path: Path) -> None:
    text = "一行\r\n" * 20_000
    (tmp_path / "big.txt").write_bytes(text.encode())
    ctx = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = ReadTextFileTool()
    call = ToolCall(call_id="big", name=tool.spec.name, arguments={"path": "big.txt"})
    raw = await DefaultToolExecutor(ToolRegistry([tool])).execute(call, ctx)
    shown = project_tool_result(
        ModelInputItem.tool_result("big", call.name, raw),
        ctx.run_id,
        tool.spec,
    )
    first = decode_tool_result(shown.content or "")
    assert {"page", "page_size", "end_page", "total_pages"}.isdisjoint(first)
    assert first["source_file"]["total_chars"] == len(text)
    assert first["range_in_source_file"]["returned_chars"] == len(first["content"]) < len(text)
    assert first["saved_result"]["total_lines"] == 20_000
    assert (
        first["source_file"]["total_lines"] == 20_000
        and first["range_in_source_file"]["start_line"] == 1
    )
    assert first["range_in_source_file"]["end_line"] < first["source_file"]["total_lines"]
    assert first["range_in_source_file"]["next_start_line"] == (
        None
        if first["range_in_saved_result"].get("partial_end_line")
        else first["range_in_source_file"]["end_line"] + 1
    )
    assert first["range_in_source_file"]["has_more"] and text.startswith(first["content"])
    events = InMemoryEventStore()
    await events.append(
        ctx.run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": call.model_dump(mode="json"),
            "output": raw,
            "output_format": "complete-v1",
        },
    )
    reader = ReadToolResultTool(LocalToolResultStore(tmp_path / "saved"), events)
    next_part = await reader.execute(
        {"ref": first["saved_result"]["ref"], "cursor": first["next_cursor"]},
        ctx,
    )
    assert next_part["saved_result"]["total_lines"] == first["source_file"]["total_lines"]
    assert text.startswith(first["content"] + next_part["content"])
    assert next_part["content"] and next_part["saved_result"]["total_chars"] == len(text)


@pytest.mark.asyncio
async def test_read_file_follows_budget_without_gaps(tmp_path: Path) -> None:
    (tmp_path / "file.txt").write_bytes("甲\r\n\r\n乙\r\n末行".encode("utf-8-sig"))
    ctx = ToolExecutionContext(
        run_id=uuid4(),
        workspace=tmp_path,
        result_output_fits=lambda page: len(page["content"]) <= 10,
    )
    tool = ReadTextFileTool()
    first = await tool.execute({"path": "file.txt", "line_count": 4}, ctx)
    assert isinstance(first, dict)
    assert first["content"] == "1: 甲\n2: \n"
    span = first["range_in_source_file"]
    assert first["source_file"]["total_chars"] == len("甲\r\n\r\n乙\r\n末行")
    assert span["returned_chars"] == len(first["content"])
    assert span["has_more"] and span["end_line"] == 2 and span["next_start_line"] == 3
    last = await tool.execute(
        {"path": "file.txt", "start_line": span["next_start_line"]},
        ctx.model_copy(update={"result_output_fits": None}),
    )
    assert isinstance(last, dict)
    assert last["content"] == "3: 乙\n4: 末行"
    assert last["range_in_source_file"]["start_line"] == 3
    assert last["range_in_source_file"]["end_line"] == last["source_file"]["total_lines"] == 4
    assert (
        last["range_in_source_file"]["next_start_line"] is None
        and not last["range_in_source_file"]["has_more"]
    )


@pytest.mark.asyncio
async def test_large_file_counts_every_line_and_handles_oversized_line(tmp_path: Path) -> None:
    (tmp_path / "file.txt").write_bytes(b"first\n" + b"x" * 150_000 + b"\nlast\n")
    ctx = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = ReadTextFileTool()
    first = await tool.execute({"path": "file.txt", "line_count": 1}, ctx)
    assert isinstance(first, dict)
    assert first["source_file"]["total_lines"] == 3
    assert (
        first["range_in_source_file"]["has_more"]
        and first["range_in_source_file"]["next_start_line"] == 2
    )
    blocked = await tool.execute({"path": "file.txt", "start_line": 2}, ctx)
    assert isinstance(blocked, dict)
    assert blocked["content"] == "" and blocked["range_in_source_file"]["has_more"]
    assert blocked["range_in_source_file"]["returned_chars"] == 0
    assert blocked["source_file"]["total_chars"] == len("first\n\nlast\n") + 150_000
    assert blocked["range_in_source_file"]["next_start_line"] is None
    assert blocked["range_in_source_file"]["end_line"] is None
    assert blocked.keys() == first.keys() and blocked["range_in_source_file"]["start_line"] is None
    last = await tool.execute({"path": "file.txt", "start_line": 3}, ctx)
    assert isinstance(last, dict)
    assert last["content"] == "3: last\n" and last["source_file"]["total_lines"] == 3
    assert not last["range_in_source_file"]["has_more"]


@pytest.mark.asyncio
async def test_range_counts_original_characters_with_mixed_newlines(tmp_path: Path) -> None:
    # A CRLF on the bounded readline boundary must count as two characters and one break.
    text = "x" * 65_536 + "\r\n中文🙂\r末尾\n"
    (tmp_path / "mixed.txt").write_bytes(text.encode("utf-8-sig"))
    ctx = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = ReadTextFileTool()
    whole = await tool.execute({"path": "mixed.txt"}, ctx)
    part = await tool.execute({"path": "mixed.txt", "start_line": 2}, ctx)
    assert (
        whole["source_file"]
        == part["source_file"]
        == {
            "path": "mixed.txt",
            "total_lines": 3,
            "total_chars": len(text),
        }
    )
    assert whole["range_in_source_file"]["returned_chars"] == len(text)
    assert part["content"] == "2: 中文🙂\n3: 末尾\n"
    assert part["range_in_source_file"]["returned_chars"] == len(part["content"])


def test_legacy_file_and_page_use_canonical_ranges_without_rewriting_events() -> None:
    run = uuid4()
    ref = f"tool-event://{run}/A"
    source = {"path": "report.txt", "total_lines": 1024, "total_chars": 19602}
    span = {
        "start_line": 300,
        "end_line": 301,
        "returned_chars": 4,
        "has_more": True,
        "next_start_line": 302,
    }
    original = {"source_file": source, "read_range": span, "content": "a\nb\n"}
    page = {
        "source_file": source,
        "read_range": span,
        "content": "a\nb\n",
        "ref": ref,
        "start_line": 1,
        "end_line": 2,
        "total_lines": 2,
        "total_chars": 4,
        "returned_chars": 4,
        "has_more": False,
    }
    for name, cid, data in [("read_text_file", "A", original), ("tool_result_read", "B", page)]:
        item = ModelInputItem.tool_result(cid, name, json.dumps(data))
        shown = decode_tool_result(project_tool_result(item, run, None).content or "")
        assert shown["source_file"] == source
        assert shown["range_in_source_file"] == span
        assert shown["saved_result"] == {"ref": ref, "total_lines": 2, "total_chars": 4}
        assert shown["range_in_saved_result"] == {
            "start_line": 1,
            "end_line": 2,
            "returned_chars": 4,
            "has_more": False,
            "next_start_line": None,
        }
        assert "read_range" not in shown and "result_range" not in shown
        assert item.content == json.dumps(data)
