from __future__ import annotations

import base64
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.domain.events import EventType
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.files import ReadTextFileTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.builtin.workspace import SearchWorkspaceTextTool
from my_agent.tools.protocol import ToolExecutionContext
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
    (tmp_path / "lines.txt").write_text(
        "".join(f"line {number}\n" for number in range(1, 301)), encoding="utf-8"
    )
    text = await ReadTextFileTool().execute(
        {"path": "lines.txt", "start_line": 200, "line_count": 61},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert text.startswith("200: line 200\n")
    assert text.endswith("260: line 260\n")
    assert "261: " not in text
