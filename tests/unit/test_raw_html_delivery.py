"""HTML is captured unchanged; only the shared model-delivery gate may page it."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from jsonschema import validate

from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import BrowserPage, WebFetchResult
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import ResultView, read_page, result_fits
from my_agent.tools.results import LocalToolResultStore

SOURCE = (
    '<!doctype html><html><head><meta charset="utf-8">'
    '<link rel="next" href="/catalog?cursor=x&amp;kind=book">'
    '<script type="application/ld+json">{"dateModified":"2026-07-29T11:34:50-04:00"}'
    "</script><style>.internal{display:none}</style></head><body>"
    "<svg><title>W3C homepage</title></svg>"
    "<math><mfrac><mn>1</mn><mn>2</mn></mfrac></math>"
    '<table><tr><td>中文🙂</td><td class="internal">999</td></tr></table>'
    '<ol start="3"><li>Step</li></ol></body></html>'
)


class Web:
    def __init__(self, source: str, content_type: str = "text/html") -> None:
        self.source = source
        self.content_type = content_type
        self.calls = 0

    async def fetch(self, url: str, **kwargs: object) -> WebFetchResult:
        self.calls += 1
        return WebFetchResult(
            url=url,
            status_code=200,
            content_type=self.content_type,
            body=self.source,
            etag='"source-version"',
        )


class Browser:
    def __init__(self, source: str) -> None:
        self.source = source
        self.calls = 0

    async def render(self, url: str, **kwargs: object) -> BrowserPage:
        self.calls += 1
        return BrowserPage(url=url, html=self.source, stderr="diagnostic")


@pytest.mark.parametrize("kind", ["web", "browser"])
async def test_default_preserves_source_and_delivers_no_derived_copy(
    tmp_path: Path,
    kind: str,
) -> None:
    tool = WebFetchTool(Web(SOURCE)) if kind == "web" else BrowserRenderTool(Browser(SOURCE))
    result = await tool.execute(
        {"url": "https://example.org/"}, ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    )
    field = "body" if kind == "web" else "html"
    assert result[field].encode("utf-8") == SOURCE.encode("utf-8")
    for key in ("readable_text", "readable_truncated", "filter_summary"):
        assert key not in result
        assert key not in tool.spec.output_schema["properties"]
    validate(result, tool.spec.output_schema)
    item = ModelInputItem.tool_result(
        "source", tool.spec.name, json.dumps(result, ensure_ascii=False)
    )
    delivered = project_tool_result(item, uuid4(), tool.spec)
    assert delivered.content != item.content  # Only the model presentation changes.
    assert (delivered.content or "").count(SOURCE) == 1
    assert decode_tool_result(item.content)[field] == SOURCE  # Event payload stays JSON.
    assert decode_tool_result(delivered.content)[field] == SOURCE
    assert "HTML-to-text conversion" in tool.spec.description


@pytest.mark.parametrize(
    "content_type", ["text/plain", "application/json", "application/xhtml+xml"]
)
async def test_web_non_html_and_xhtml_keep_body_and_metadata(
    tmp_path: Path,
    content_type: str,
) -> None:
    source = SOURCE if "html" in content_type else '{"text":"中文", "value":42}'
    tool = WebFetchTool(Web(source, content_type))
    result = await tool.execute(
        {"url": "https://example.org/"}, ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    )
    assert result["body"] == source
    assert result["content_type"] == content_type
    assert result["etag"] == '"source-version"'
    assert result["source_coverage"] == "not_verified_by_tool"
    assert "readable_text" not in result


@pytest.mark.parametrize("kind", ["web", "browser"])
@pytest.mark.parametrize("with_blob", [False, True])
async def test_long_raw_html_recovers_and_searches_without_conversion(
    tmp_path: Path,
    kind: str,
    with_blob: bool,
) -> None:
    source = SOURCE + '<script type="application/json">"' + "x" * 80_000
    source += '"</script><div data-evidence="UNIQUE-RAW-END">完整末尾🙂</div>'
    backend = Web(source) if kind == "web" else Browser(source)
    tool = WebFetchTool(backend) if isinstance(backend, Web) else BrowserRenderTool(backend)
    store = LocalToolResultStore(tmp_path / "blobs")
    events = InMemoryEventStore()
    run_id = uuid4()
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)
    executor = DefaultToolExecutor(ToolRegistry([tool]), result_store=store if with_blob else None)
    call = ToolCall(
        call_id="source", name=tool.spec.name, arguments={"url": "https://example.org/"}
    )
    output = await executor.execute_with_artifacts(call, context)
    field = "body" if kind == "web" else "html"
    assert decode_tool_result(output.output)[field] == source
    await events.append(
        run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": call.model_dump(mode="json"),
            "output": output.output,
            "output_format": "complete-v1",
        },
    )
    first = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result("source", tool.spec.name, output.output),
            run_id,
            tool.spec,
        ).content
    )
    assert first["delivery_status"] == "partial"
    assert first["source_truncated"] is False
    assert first["recoverable"] and first["next_cursor"]
    reader = ReadToolResultTool(store, events)
    searcher = SearchToolResultTool(store, events)
    found = await searcher.execute({"ref": first["ref"], "query": "UNIQUE-RAW-END"}, context)
    assert found["matches"]
    complete, cursor = first["content"], first["next_cursor"]
    seen: set[str] = set()
    while cursor:
        assert cursor not in seen
        seen.add(cursor)
        page = await reader.execute({"ref": first["ref"], "cursor": cursor, "limit": 2000}, context)
        assert result_fits("tool_result_read", max_bytes=reader.spec.max_result_bytes)(page)
        complete += page["content"]
        cursor = page["next_cursor"]
    assert complete == ResultView.from_text(output.output).text
    assert source in complete
    assert backend.calls == 1
    assert "readable_text" not in decode_tool_result(output.output)


@pytest.mark.parametrize("capacity", [766, 767, 768, 769, 770])
def test_line_alignment_rechecks_the_final_metadata_budget(capacity: int) -> None:
    # At this boundary ending on the newline turns two `true` flags into
    # longer `false` flags. A shorter body can therefore make the envelope larger.
    source = "x" * 50 + "\n" + "y" * 1000
    view = ResultView.from_text(source)

    def fits(data: object) -> bool:
        return len(json.dumps(data)) <= capacity

    ref = "tool-event://fixture/call"
    page = read_page(view, ref, fits, limit=2000)
    complete = page["content"]
    seen: set[str] = set()
    while page["next_cursor"]:
        assert fits(page)
        cursor = page["next_cursor"]
        assert cursor not in seen
        seen.add(cursor)
        page = read_page(view, ref, fits, cursor=cursor, limit=2000)
        complete += page["content"]
    assert fits(page)
    assert complete == source
