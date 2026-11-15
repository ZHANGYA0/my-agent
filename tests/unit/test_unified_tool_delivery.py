"""Full capture and the only automatic delivery gate, independent of an LLM."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, RunState
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.builtin.results import ReadToolResultTool
from my_agent.tools.external_protocol import BrowserInteractionResult, BrowserPage
from my_agent.tools.failures import PublicToolError, ToolFailureCode
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.readable import html_preview, html_table_summary
from my_agent.tools.result_paging import ResultView, result_fits
from my_agent.tools.results import LocalToolResultStore


def test_full_html_projection_preserves_tables_cells_navigation_and_tail() -> None:
    cell = "long-cell-" * 100
    row = "<tr>" + "".join(f"<td>{n}:{cell}</td>" for n in range(15)) + "</tr>"
    table = "<table>" + row * 30 + "</table>"
    nav = "<nav>" + "".join(f'<a href="/{n}">link {n}</a>' for n in range(60)) + "</nav>"
    html = table * 6 + nav + "<p>UNIQUE-END</p>"
    tables = html_table_summary(html)
    text, omitted = html_preview(html, "https://example.org")
    assert "## Table 6" in tables and "Row 30:" in tables
    assert f"14:{cell}" in tables
    assert "UNIQUE-END" in text and "link 59 <https://example.org/59>" in text
    assert not omitted and len(text) > 16_000


def test_small_400_line_result_is_not_automatically_cut_at_100_lines() -> None:
    raw = "\n".join(f"line-{n}" for n in range(400))
    item = ModelInputItem.tool_result("call", "fixture", raw)
    state = RunState(run_id=uuid4(), items=[item])
    request = DefaultContextBuilder().build(state, [])
    assert request.items[0].content == raw
    assert state.items[0].content == raw


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        "\n".join(f"line-{n}: " + "x" * 30 for n in range(4000)),
        '中文🙂"\\\t' * 20_000,
        json.dumps({"truncated": True, "body": "x" * 80_000}),
    ],
    ids=["long-lines", "unicode-single-line", "source-truncation-field"],
)
async def test_full_event_recovers_exactly_without_blob_or_nested_spooling(
    tmp_path: Path,
    raw: str,
) -> None:
    run_id = uuid4()
    events = InMemoryEventStore()
    await events.append(
        run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": {"call_id": "origin", "name": "fixture", "arguments": {}},
            "output": raw,
            "output_format": "complete-v1",
        },
    )
    source = ModelInputItem.tool_result("origin", "fixture", raw)
    first = decode_tool_result(project_tool_result(source, run_id, None).content or "{}")
    assert first["delivery_status"] == "partial"
    assert "truncated" not in first  # Source and delivery truncation are distinct.
    assert source.content == raw
    if "line-" in raw:
        assert first["end_line"] > 100
    ref = first["result_ref"]
    reader = ReadToolResultTool(LocalToolResultStore(tmp_path / "absent"), events)
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)
    content, cursor = first["content"], first["next_cursor"]
    seen: set[str] = set()
    while cursor:
        assert cursor not in seen
        seen.add(cursor)
        page = await reader.execute({"ref": ref, "cursor": cursor, "limit": 2000}, context)
        assert result_fits("tool_result_read", max_bytes=reader.spec.max_result_bytes)(page)
        assert page["ref"] == ref and "result_ref" not in page
        content += page["content"]
        cursor = page["next_cursor"]
    assert content == ResultView.from_text(raw).text
    assert not any(path.is_file() for path in (tmp_path / "absent").rglob("*"))


def test_metadata_fallback_preserves_recovery_route() -> None:
    raw = json.dumps({"document_images": [{"large": "x" * 100_000}], "content": "body"})
    page = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result("large-metadata", "read_document", raw),
            uuid4(),
            None,
        ).content
        or "{}"
    )
    assert page["has_more"] and page["next_cursor"]
    assert page["result_ref"] == page["ref"]


@pytest.mark.asyncio
@pytest.mark.parametrize("interactive", [False, True])
async def test_source_capture_cut_is_failure_not_context_paging(
    tmp_path: Path,
    interactive: bool,
) -> None:
    class Browser:
        async def render(self, url, **kwargs):
            return BrowserPage(url=url, html="partial source", truncated=True)

        async def interact(self, url, steps, **kwargs):
            return BrowserInteractionResult(
                url=url, title="partial", html="partial source", truncated=True, path=None
            )

    tool = BrowserInteractTool(Browser()) if interactive else BrowserRenderTool(Browser())
    with pytest.raises(PublicToolError) as caught:
        await tool.execute(
            {"url": "https://example.org", "steps": []},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert caught.value.code == ToolFailureCode.SOURCE_RESPONSE_TRUNCATED
    assert caught.value.source_response and caught.value.source_response.truncated
