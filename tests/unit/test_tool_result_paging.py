from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor, ToolOutputError
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import ResultView, read_page, result_fits, search_page
from scripts.verify_tool_result_paging import CountingStore, FixtureTool, exercise_case, make_cases


@pytest.mark.asyncio
@pytest.mark.parametrize("case", make_cases(), ids=lambda case: case[0])
async def test_synthetic_end_to_end_paging(tmp_path: Path, case: tuple[str, Any, str]) -> None:
    report = await exercise_case(tmp_path, *case)
    assert report["passed"]


def test_cursor_binds_source_view_and_search_query() -> None:
    view = ResultView.from_text("first\nsecond\nthird")
    cursor = view.cursor("original", 6)
    assert view.position("original", cursor) == 6
    for ref, candidate in [("other", view), ("original", ResultView.from_text("changed"))]:
        with pytest.raises(ValueError, match="Invalid cursor"):
            candidate.position(ref, cursor)
    with pytest.raises(ValueError):
        view.position("original", "malformed")
    page = search_page(view, "original", "i", result_fits("tool_result_search"), max_matches=1)
    with pytest.raises(ValueError, match="changed query"):
        search_page(view, "original", "e", result_fits("tool_result_search"),
                    cursor=page["next_cursor"])


def test_read_budget_cannot_cause_empty_cursor_loop() -> None:
    with pytest.raises(ValueError, match="budget"):
        read_page(ResultView.from_text("abc"), "ref", lambda value: False)


def test_empty_result_and_jump_to_end_do_not_claim_complete_coverage() -> None:
    fits = result_fits("tool_result_read")
    empty = read_page(ResultView.from_text(""), "ref", fits)
    assert empty["content"] == "" and empty["next_cursor"] is None
    assert empty["start_line"] is None and empty["total_lines"] == 0
    last = read_page(ResultView.from_text("first\nlast"), "ref", fits, start_line=2)
    assert last["content"] == "last" and not last["has_more"]
    assert "End of the saved result view" in last["guidance"]
    assert "Partial view" not in last["guidance"]
    assert "does not prove" not in last["guidance"]
    with pytest.raises(ValueError):
        read_page(ResultView.from_text("first\nlast"), "ref", fits, start_line=99)


def test_unicode_and_json_escaping_counted_in_shared_budget() -> None:
    fits = result_fits("tool_result_read")
    text = '\0"\\\t中文🙂' * 5000
    view = ResultView.from_text(text)
    first = read_page(view, "ref", fits)
    assert first["partial_line"] and first["content"]
    assert fits(first)
    assert not first["content"].endswith("�")
    next_page = read_page(view, "ref", fits, cursor=first["next_cursor"])
    assert next_page["partial_start_line"]
    assert text.startswith(first["content"] + next_page["content"])


def test_read_page_uses_extended_budget_without_hidden_16k_character_cap() -> None:
    text = "x" * 20_000
    fits = result_fits("tool_result_read")
    page = read_page(ResultView.from_text(text), "ref", fits)

    assert page["content"] == text
    assert not page["has_more"]
    assert page["next_cursor"] is None
    assert fits(page)
    tokens = HeuristicTokenEstimator().estimate_items([
        ModelInputItem.tool_result("result-page", "tool_result_read", json.dumps(page)),
    ], include_media=False)
    assert 2_000 < tokens <= 10_000


def test_extended_budget_still_limits_tokens_and_serialized_bytes() -> None:
    assert not result_fits("tool_result_read")("x" * 40_000)
    assert not result_fits("tool_result_read", max_bytes=4096)("x" * 5000)
    fits = result_fits("tool_result_read", max_bytes=4096)
    page = read_page(ResultView.from_text("x" * 20_000), "ref", fits)
    assert page["content"] and page["has_more"] and page["partial_end_line"]
    assert len(json.dumps(page, ensure_ascii=False).encode("utf-8")) <= 4096
    assert fits(page)


@pytest.mark.asyncio
async def test_medium_result_is_inline_without_unnecessary_capture(tmp_path: Path) -> None:
    text = "\n".join(f"ROW-{number:04d} | " + "x" * 35 for number in range(400))
    store = CountingStore(tmp_path / "results")
    executor = DefaultToolExecutor(ToolRegistry([FixtureTool(text)]), result_store=store)
    outcome = await executor.execute_with_artifacts(
        ToolCall(call_id="medium", name="fixture_result", arguments={}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert outcome.output == text
    assert outcome.artifacts == []
    assert store.saves == 0


def test_json_view_decodes_multiline_strings_without_losing_other_fields() -> None:
    raw = json.dumps({"content": "alpha\nbeta", "metadata": {"id": 17}}, ensure_ascii=False)
    view = ResultView.from_text(raw)
    assert '[$["content"]]\nalpha\nbeta\n' in view.text
    assert '[$["metadata"]["id"]]\n17\n' in view.text
    assert len(view.starts) == 5


@pytest.mark.asyncio
async def test_bounded_tool_contract_violation_is_not_spooled(tmp_path: Path) -> None:
    class BrokenPagingTool(FixtureTool):
        bounded_output = True

    store = CountingStore(tmp_path / "results")
    executor = DefaultToolExecutor(ToolRegistry([BrokenPagingTool("x" * 60000)]),
                                   result_store=store)
    with pytest.raises(ToolOutputError, match="not recursively stored"):
        await executor.execute(
            ToolCall(call_id="broken", name="fixture_result", arguments={}),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert store.saves == 0


@pytest.mark.asyncio
async def test_cached_view_still_checks_permissions_and_source_integrity(tmp_path: Path) -> None:
    events = InMemoryEventStore()
    store = CountingStore(tmp_path / "results")
    run = uuid4()
    stored = await store.save_text(run, "source", "line\n" * 500)
    await events.append(run, EventType.RUN_STARTED,
                        {"input": "test", "model": "none", "instructions": "test"})
    await events.append(run, EventType.TOOL_COMPLETED,
                        {"call": {"call_id": "source", "name": "run_command", "arguments": {}},
                         "output": json.dumps({"stdout_ref": stored.ref})})
    reader = ReadToolResultTool(store, events)
    context = ToolExecutionContext(run_id=run, workspace=tmp_path)
    await reader.execute({"ref": stored.ref}, context)
    with pytest.raises(PermissionError):
        await reader.execute({"ref": stored.ref}, context.model_copy(update={"run_id": uuid4()}))
    from my_agent.artifacts.local import ArtifactIntegrityError

    store.capture_blob_path(stored.sha256).write_text("tampered", encoding="utf-8")
    with pytest.raises(ArtifactIntegrityError):
        await reader.execute({"ref": stored.ref}, context)


@pytest.mark.asyncio
async def test_mixed_modes_are_rejected(tmp_path: Path) -> None:
    reader = ReadToolResultTool(CountingStore(tmp_path), InMemoryEventStore())
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    with pytest.raises(ValueError, match="not mix"):
        await reader.execute({"ref": "unused", "cursor": "cursor", "offset_bytes": 0}, context)
    with pytest.raises(ValueError, match="not both"):
        await reader.execute({"ref": "unused", "cursor": "cursor", "start_line": 1}, context)
    searcher = SearchToolResultTool(CountingStore(tmp_path), InMemoryEventStore())
    with pytest.raises(ValueError, match="not mix"):
        await searcher.execute({"ref": "unused", "query": "x", "cursor": "cursor",
                               "offset_bytes": 0}, context)


@pytest.mark.asyncio
async def test_concurrent_view_builds_count_cache_entry_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from my_agent.tools.builtin.results import _ResultAccessor

    events = InMemoryEventStore()
    store = CountingStore(tmp_path / "results")
    run = uuid4()
    stored = await store.save_text(run, "source", "same\n" * 150_000)
    await events.append(run, EventType.TOOL_COMPLETED,
                        {"call": {"name": "run_command"},
                         "output": json.dumps({"stdout_ref": stored.ref})})
    barrier = threading.Barrier(4, timeout=10)
    original = ResultView.from_text

    def build(raw: str) -> ResultView:
        barrier.wait()
        return original(raw)

    monkeypatch.setattr(ResultView, "from_text", build)
    accessor = _ResultAccessor(store, events)
    context = ToolExecutionContext(run_id=run, workspace=tmp_path)
    views = await asyncio.gather(*(accessor.view(stored.ref, context) for _ in range(4)))
    assert all(view is views[0] for view in views)
    assert len(accessor._views) == 1
    assert accessor._view_chars == len(views[0].text)
