from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import BrowserPage, WebFetchResult
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.readable import html_filter_summary, html_preview, html_table_summary
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


def test_html_preview_is_bounded_and_keeps_source_links() -> None:
    html = (
        '<html><head><title>Useful page</title><meta name="description" '
        'content="A short source summary"></head><body><nav>Menu '
        '<a href="/browse">Browse</a></nav>'
        "<script>do_not_show()</script><main><h1>Answer evidence</h1>"
        '<a href="/source">Primary source</a></main></body></html>'
    )
    preview, truncated = html_preview(html, "https://example.test/page")

    assert "Useful page" in preview
    assert "A short source summary" in preview
    assert "Answer evidence" in preview
    assert "Primary source <https://example.test/source>" in preview
    assert "do_not_show" not in preview
    assert "Menu Browse <https://example.test/browse>" in preview
    assert preview.count("Browse <https://example.test/browse>") == 1
    assert truncated is False


def test_html_preview_keeps_svg_chart_text_without_graphics_or_scripts() -> None:
    html = (
        "<main><p>Share of women in computing</p>"
        '<svg viewBox="0 0 100 100"><path d="M0 0 L100 100" />'
        '<text x="0">1995</text><text x="50">37%</text>'
        '<text x="75">2017</text><text x="100">24%</text>'
        "<script>do_not_show()</script></svg></main>"
    )

    preview, truncated = html_preview(html, "https://example.test/chart")

    assert "Share of women in computing" in preview
    assert "1995\n37%\n2017\n24%" in preview
    assert "M0 0 L100 100" not in preview
    assert "do_not_show" not in preview
    assert truncated is False


def test_html_preview_preserves_image_resources_and_their_local_context() -> None:
    html = (
        '<main><h2>Primary exhibit</h2><a href="/detail">'
        '<img alt="Exhibit photograph" src="data:image/gif;base64,AAAA" '
        'data-original="/photos/exhibit.jpg"></a><p>Photographed in 2021.</p>'
        '<img alt="Comparison" data-src="//cdn.example.test/other.png">'
        '<img src="javascript:alert(1)"><img alt="hidden" src="/hidden.jpg" '
        'aria-hidden="true"></main><script><img src="/script.jpg"></script>'
    )

    preview, truncated = html_preview(html, "https://example.test/gallery")

    assert preview.index("## Primary exhibit") < preview.index("[Image: Exhibit photograph]")
    assert ("[Image: Exhibit photograph] <https://example.test/photos/exhibit.jpg>") in preview
    assert "<https://example.test/detail>" in preview
    assert preview.index("[Image: Exhibit photograph]") < preview.index("Photographed in 2021.")
    assert "[Image: Comparison] <https://cdn.example.test/other.png>" in preview
    assert "Photographed in 2021." in preview
    assert "base64" not in preview
    assert "javascript" not in preview
    assert "[aria-hidden=true] [Image: hidden] <https://example.test/hidden.jpg>" in preview
    assert "script.jpg" not in preview
    assert truncated is False


def test_image_discovery_never_turns_a_long_resource_url_into_a_different_url() -> None:
    url = "https://images.example.test/asset?variant=" + "x" * 1_000
    html = f'<main><img src="{url}" alt="Exhibit"></main>'
    preview, truncated = html_preview(html, "https://example.test/")
    assert f"<{url}>" in preview
    assert truncated is False
    bounded, truncated = html_preview(html, "https://example.test/", max_chars=500)
    assert "https://images.example.test/asset" not in bounded
    assert truncated is True


def test_html_projection_does_not_silently_cap_image_links() -> None:
    html = "<main>" + "".join(f'<img src="/{i}.png">' for i in range(100)) + "</main>"
    preview, truncated = html_preview(html, "https://example.test", max_chars=10_000)

    assert preview.count("[Image:") == 100
    assert truncated is False


def test_html_preview_ignores_markup_indentation_before_relevant_content() -> None:
    empty_layout = "<div> \n\t </div>" * 5_000
    html = f"<main>{empty_layout}<h2>ARTICLE VII</h2><p>Rule 701</p></main>"

    preview, truncated = html_preview(html, "https://example.test/rules", max_chars=200)

    assert "ARTICLE VII" in preview
    assert "Rule 701" in preview
    assert truncated is False


def test_html_preview_preserves_heading_and_list_structure() -> None:
    html = (
        "<main><h2>ARTICLE VI</h2><ul><li>Rule 601</li></ul>"
        "<h2>ARTICLE VII</h2><ul><li>Rule 701. Lay Witnesses</li>"
        "<li>Rule 702. Expert Witnesses</li></ul></main>"
    )

    preview, truncated = html_preview(html, "https://example.test/rules")

    assert "## ARTICLE VI\n- Rule 601" in preview
    assert "## ARTICLE VII\n- Rule 701. Lay Witnesses\n- Rule 702. Expert Witnesses" in preview
    assert truncated is False


def test_html_filter_summary_prioritizes_bounded_faceted_search_choices() -> None:
    html = (
        "<main><p>Thousands of long search results</p></main>"
        '<div class="facet-group" data-title="Language">'
        '<a data-title="English" data-count="3752" href="?lang=eng">English</a>'
        '<a data-title="Unknown" data-count="52" href="?lang=unknown">Unknown</a>'
        '</div><div class="facet-group" data-title="Access">'
        '<a data-title="Open access" data-count="100" href="?access=open">Open</a>'
        "</div>"
    )

    summary = html_filter_summary(html)

    assert summary == (
        "## Available filters\n"
        "- Language: English (3752); Unknown (52)\n"
        "- Access: Open access (100)"
    )


def test_html_table_summary_preserves_bounded_rows_and_cells() -> None:
    html = (
        "<table><thead><tr><th>Rank</th><th>Title</th><th>Gross</th></tr></thead>"
        "<tbody><tr><td>1</td><td>Alpha</td><td>$10</td></tr>"
        "<tr><td>2</td><td>Beta | Redux</td><td>$9</td></tr></tbody></table>"
    )

    summary = html_table_summary(html)
    preview, _ = html_preview(html, "https://example.test/ranking")

    assert summary == (
        "## Table 1\n"
        "Row 1: Rank | Title | Gross\n"
        "Row 2: 1 | Alpha | $10\n"
        "Row 3: 2 | Beta \\| Redux | $9"
    )
    assert summary in preview


async def test_web_fetch_raw_html_is_paged_without_conversion(tmp_path: Path) -> None:
    html = "<html><body><main><h1>Relevant finding</h1>" + "<p>noise</p>" * 4_000

    class Web:
        async def fetch(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            del timeout_seconds, max_bytes, headers
            return WebFetchResult(url=url, status_code=200, content_type="text/html", body=html)

    tool = WebFetchTool(Web())
    store = LocalToolResultStore(tmp_path / "blobs")
    executor = DefaultToolExecutor(ToolRegistry([tool]), result_store=store)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    result = await executor.execute_with_artifacts(
        ToolCall(call_id="page-1", name="web_fetch", arguments={"url": "https://example.test"}),
        context,
    )
    original_result = json.loads(result.output)
    assert original_result["body"] == html
    assert "readable_text" not in original_result
    assert "readable_truncated" not in original_result
    envelope = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result("page-1", "web_fetch", result.output),
            context.run_id,
            tool.spec,
        ).content
        or "{}"
    )

    assert envelope["delivery_status"] == "partial"
    assert envelope["source_truncated"] is False
    # The existing line-aligned delivery gate may stop before a huge HTML line.
    # It must expose the original body field and a continuation, not make a preview.
    assert '[$["body"]]' in envelope["content"]
    assert envelope["next_cursor"]
    chunk = await store.read_text(
        f"tool-result://{context.run_id}/{result.artifacts[0].sha256}",
        run_id=context.run_id,
        offset_bytes=0,
        limit_bytes=100_000,
    )
    original_result = json.loads(chunk.content)
    assert original_result["body"] == html
    assert "readable_text" not in original_result


async def test_browser_render_keeps_only_original_html_without_preview(tmp_path: Path) -> None:
    class Browser:
        async def render(
            self, url: str, *, timeout_seconds: float, context: ToolExecutionContext
        ) -> BrowserPage:
            del timeout_seconds, context
            return BrowserPage(url=url, html="<main><p>Visible page text</p></main>")

    result = await BrowserRenderTool(Browser()).execute(
        {"url": "https://example.test"},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert "readable_text" not in result
    assert "readable_truncated" not in result
    assert "filter_summary" not in result
    assert result["html"] == "<main><p>Visible page text</p></main>"
