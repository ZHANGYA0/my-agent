"""Character metadata describes immutable readable views, not source file byte sizes."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.tool_data_boundary import unwrap_tool_data
from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result, render_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, RunState, ToolCall, ToolSpec
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.results import ReadToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import (
    ResultView,
    fit_prefix,
    read_page,
    readable_size,
    result_fits,
    search_page,
)
from my_agent.tools.results import LocalToolResultStore, ToolResultChunk


@pytest.mark.parametrize(
    "text",
    [
        "",
        "last line",
        "first\nlast\n",
        "a\r\nb\r\n",
        "中文🙂a\u0301\n" * 2500,
        "A" * 8000 + "\n" + "中文🙂" * 6000 + "\nlast",
    ],
    ids=["empty", "one-line", "trailing-newline", "crlf", "unicode", "huge-line"],
)
def test_every_page_has_exact_constant_time_character_counts(text: str) -> None:
    view = ResultView.from_text(text)
    fits = result_fits("tool_result_read", max_bytes=4096)
    page = read_page(view, "ref", fits, limit=2000)
    assert readable_size(text) == {
        "total_lines": page["total_lines"],
        "total_chars": page["total_chars"],
    }
    recovered: list[str] = []
    cursors: set[str] = set()
    while True:
        assert page["total_chars"] == len(view.text)
        assert page["total_lines"] == len(view.starts)
        assert page["returned_chars"] == len(page["content"])
        assert fits(page)
        recovered.append(page["content"])
        assert decode_tool_result(render_tool_result(page)) == page
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        cursor = page["next_cursor"]
        assert cursor not in cursors and page["returned_chars"] > 0
        cursors.add(cursor)
        page = read_page(view, "ref", fits, cursor=cursor, limit=2000)
    assert "".join(recovered) == view.text


def test_characters_are_code_points_not_utf8_bytes_words_or_graphemes() -> None:
    page = read_page(ResultView.from_text("中文🙂a\u0301"), "ref", lambda _: True)
    assert page["total_chars"] == page["returned_chars"] == 5
    assert len(page["content"].encode("utf-8")) == 13


def test_empty_and_eof_reads_keep_total_but_return_zero() -> None:
    view = ResultView.from_text("alpha\nbeta")
    for kwargs in (
        {"start_line": len(view.starts) + 1},
        {"cursor": view.cursor("ref", len(view.text))},
    ):
        page = read_page(view, "ref", lambda _: True, **kwargs)
        assert page["total_chars"] == len(view.text)
        assert page["returned_chars"] == 0 and page["content"] == ""
        assert not page["has_more"] and page["next_cursor"] is None


def test_counts_use_json_readable_view_not_native_source_metadata() -> None:
    source = {
        "total_chars": 99999,
        "total_characters": 88888,
        "unknown": {"preserve": [False, None, 7]},
        "body": "中文🙂\nexact",
    }
    raw = json.dumps(source, ensure_ascii=False)
    view = ResultView.from_text(raw)
    page = read_page(view, "ref", lambda _: True, limit=2000)
    assert page["total_chars"] == len(view.text)
    assert page["total_chars"] != len(raw)
    assert '[$["total_chars"]]\n99999\n' in page["content"]
    assert '[$["total_characters"]]\n88888\n' in page["content"]
    assert '[$["unknown"]["preserve"][1]]\nnull\n' in page["content"]
    assert source["body"] in page["content"]


def test_search_counts_view_and_scanned_range_without_inventing_returned_chars() -> None:
    view = ResultView.from_text("中文🙂\n" * 2000 + "needle")
    fits = result_fits("tool_result_search")
    first = search_page(view, "ref", "needle", fits, max_scan_chars=100)
    assert first["total_chars"] == len(view.text)
    assert first["scanned_chars"] == 100 and first["has_more"]
    assert "returned_chars" not in first  # Search contexts can overlap; not a contiguous page.
    end = search_page(view, "ref", "needle", fits, cursor=first["next_cursor"])
    assert end["total_chars"] == first["total_chars"]
    assert len(end["matches"]) == 1
    hit = read_page(view, "ref", fits, cursor=end["matches"][0]["read_cursor"])
    assert "needle" in hit["content"]
    assert hit["returned_chars"] == len(hit["content"])


def test_stats_do_not_rebuild_or_scan_readable_view(monkeypatch: pytest.MonkeyPatch) -> None:
    view = ResultView.from_text("header\n" + "中文🙂" * 5000)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Page statistics must reuse the existing view")

    monkeypatch.setattr(ResultView, "from_text", forbidden)
    monkeypatch.setattr("my_agent.tools.result_paging._render", forbidden)
    page = read_page(view, "ref", result_fits("tool_result_read", max_bytes=4096))
    assert page["returned_chars"] > 0 and page["total_chars"] == len(view.text)


@pytest.mark.parametrize("budget", [1024, 4096, 65536])
def test_initial_delivery_and_minimal_fallback_have_counts_and_recovery(budget: int) -> None:
    raw = "中文🙂\n" * 20_000
    spec = ToolSpec(
        name="fixture", description="test", input_schema={"type": "object"}, max_result_bytes=budget
    )
    item = ModelInputItem.tool_result("origin", spec.name, raw)
    page = decode_tool_result(project_tool_result(item, uuid4(), spec).content or "")
    assert page["total_chars"] == len(raw)
    assert page["returned_chars"] == len(page["content"])
    assert page["total_lines"] == 20_000
    assert "delivery_truncated" not in page
    assert page["delivery_status"] == "partial" and page["recoverable"]
    assert page["ref"] == page["result_ref"]
    assert result_fits(spec.name, "origin", max_bytes=budget)(page)
    assert item.content == raw
    following = read_page(
        ResultView.from_text(raw),
        page["ref"],
        result_fits("tool_result_read"),
        cursor=page["next_cursor"],
    )
    assert raw.startswith(page["content"] + following["content"])


def test_source_owned_flag_and_unknown_fields_survive_framework_deduplication() -> None:
    raw = json.dumps(
        {"delivery_truncated": "source-owned", "new_field": {"id": 7}, "body": "line\n" * 30_000}
    )
    spec = ToolSpec(name="fixture", description="test", input_schema={"type": "object"})
    original = ModelInputItem.tool_result("origin", spec.name, raw)
    page = decode_tool_result(project_tool_result(original, uuid4(), spec).content or "")
    assert "delivery_truncated" not in page  # Only the framework duplicate was removed.
    assert '[$["delivery_truncated"]]\nsource-owned\n' in page["content"]
    assert '[$["new_field"]["id"]]\n7\n' in page["content"]
    assert original.content == raw


def test_short_results_do_not_gain_new_meta() -> None:
    raw = {"value": 42, "delivery_truncated": "source-owned"}
    original = ModelInputItem.tool_result("small", "fixture", json.dumps(raw))
    result = project_tool_result(original, uuid4(), None)
    assert decode_tool_result(result.content or "") == raw


async def test_blob_continuation_reuses_view_and_only_performs_existing_validation_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Store(LocalToolResultStore):
        calls = 0

        async def read_text(
            self,
            ref: str,
            *,
            run_id: UUID,
            offset_bytes: int,
            limit_bytes: int,
        ) -> ToolResultChunk:
            self.calls += 1
            return await super().read_text(
                ref, run_id=run_id, offset_bytes=offset_bytes, limit_bytes=limit_bytes
            )

    store = Store(tmp_path / "blobs")
    events = InMemoryEventStore()
    run = uuid4()
    raw = "header\n" + "中文🙂" * 20_000
    saved = await store.save_text(run, "source", raw)
    await events.append(
        run,
        EventType.TOOL_COMPLETED,
        {
            "call": {"name": "run_command"},
            "output": json.dumps({"stdout_ref": saved.ref}),
        },
    )
    builds = 0
    original = ResultView.from_text

    def build(text: str) -> ResultView:
        nonlocal builds
        builds += 1
        return original(text)

    monkeypatch.setattr(ResultView, "from_text", build)
    reader = ReadToolResultTool(store, events)
    executor = DefaultToolExecutor(ToolRegistry([reader]))
    context = ToolExecutionContext(run_id=run, workspace=tmp_path)
    first = decode_tool_result(
        await executor.execute(
            ToolCall(
                call_id="first",
                name="tool_result_read",
                arguments={"ref": saved.ref},
            ),
            context,
        )
    )
    assert builds == 1 and store.calls == 2  # Source check and initial full view build.
    second = decode_tool_result(
        await executor.execute(
            ToolCall(
                call_id="next",
                name="tool_result_read",
                arguments={"ref": saved.ref, "cursor": first["next_cursor"]},
            ),
            context,
        )
    )
    assert builds == 1 and store.calls == 3  # Only the existing source validation read.
    assert first["total_chars"] == second["total_chars"] == len(raw)
    assert second["returned_chars"] == len(second["content"])
    assert raw.startswith(first["content"] + second["content"])
    legacy = decode_tool_result(
        await executor.execute(
            ToolCall(
                call_id="legacy",
                name="tool_result_read",
                arguments={"ref": saved.ref, "offset_bytes": 0, "limit_bytes": 128},
            ),
            context,
        )
    )
    assert legacy["returned_bytes"] == 128
    assert "total_chars" not in legacy  # Raw byte chunks are not readable-view pages.


def test_full_page_probe_avoids_binary_search_without_changing_the_budget() -> None:
    probes: list[int] = []

    def build(count: int) -> dict[str, int]:
        probes.append(count)
        return {"count": count}

    assert fit_prefix(9000, build, lambda value: value["count"] <= 9000) == 9000
    assert probes == [0, 9000]
    probes.clear()
    assert fit_prefix(9000, build, lambda value: value["count"] <= 3000) == 3000
    assert max(probes) == 9000  # Failed full-page check still falls back losslessly.
    probes.clear()
    assert fit_prefix(200_000, build, lambda value: value["count"] <= 3000) == 3000
    assert 200_000 not in probes  # No giant speculative full-page allocation.
    assert max(probes) == 100_000  # Same first bounded probe as the original algorithm.


@pytest.mark.parametrize("failed", [False, True])
def test_stats_and_source_data_reach_provider_without_changing_event_content(failed: bool) -> None:
    source = {"unexpected_metadata": {"preserve": True}, "body": "中文🙂\r\n" * 12_000}
    raw = json.dumps(source, ensure_ascii=False)
    original = ModelInputItem.tool_result(
        "origin", "fixture", raw, is_error=failed, context_trust="untrusted_external"
    )
    state = RunState(run_id=uuid4(), items=[original])
    request = DefaultContextBuilder().build(state, [])
    delivered = request.items[0]
    assert delivered.content is not None
    page = decode_tool_result(unwrap_tool_data(delivered.content))
    assert page["total_chars"] == len(ResultView.from_text(raw).text)
    assert page["returned_chars"] == len(page["content"])
    assert page["status"] == ("failed" if failed else "completed")
    assert '[$["unexpected_metadata"]["preserve"]]\ntrue\n' in page["content"]
    assert "中文🙂\r\n" in page["content"]
    wire = OpenAIResponsesProvider._to_openai_item(delivered)
    assert wire["output"] == delivered.content
    assert state.items[0].content == raw
