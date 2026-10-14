from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import WebFetchResult
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.readable import html_preview
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


@pytest.mark.parametrize("tag", ["link", "a"])
def test_semantic_next_is_kept_before_long_body(tag: str) -> None:
    html = f'<head><{tag} rel="next" href="/catalog?cursor=opaque&amp;kind=book"></head>'
    html += "<main>" + "long catalog entry " * 10_000 + "</main>"
    text, cut = html_preview(html, "https://example.org/catalog")
    assert "next href: /catalog?cursor=opaque&kind=book" in text[:600]
    assert "## Source pagination" in text
    assert "not local tool-result pages" not in text  # No converter-generated instructions.
    assert not cut


@pytest.mark.parametrize("href", ["javascript:alert(1)", "data:text/html,unsafe", "file:///x"])
def test_unsafe_pagination_is_not_presented_as_a_followable_link(href: str) -> None:
    text, _ = html_preview(f'<link rel="next" href="{href}">', "https://example.org/")
    assert "next href:" not in text


def test_oversized_href_is_not_silently_cut_into_an_invented_url() -> None:
    text, cut = html_preview(
        '<link rel="next" href="/' + "x" * 1_025 + '">', "https://example.org/"
    )
    assert "next href: /" + "x" * 1_025 in text
    assert not cut


def test_archive_relative_href_is_not_rewritten_to_a_guessed_capture() -> None:
    text, _ = html_preview(
        '<link rel="next" href="/catalog?page=2">',
        "https://archive.example/replay/2022id_/https://origin.example/catalog",
    )
    assert "next href: /catalog?page=2" in text
    assert "https://archive.example/catalog?page=2" not in text
    assert "verified capture metadata" not in text


async def test_navigation_survives_real_executor_display_paging(tmp_path: Path) -> None:
    raw = '<head><link rel="next" href="/catalog?cursor=xyz"></head><main>'
    raw += "catalog row\n" * 30_000 + "</main>"

    class Client:
        async def fetch(self, url: str, **kwargs: object) -> WebFetchResult:
            return WebFetchResult(url=url, status_code=200, content_type="text/html", body=raw)

    tool = WebFetchTool(Client())
    executor = DefaultToolExecutor(
        ToolRegistry([tool]), result_store=LocalToolResultStore(tmp_path / "results")
    )
    output = await executor.execute(
        ToolCall(call_id="catalog", name="web_fetch", arguments={"url": "https://example.org/"}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    preview = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result("catalog", "web_fetch", output), uuid4(), tool.spec
        ).content
        or "{}"
    )
    assert preview["recoverable"] and preview["next_cursor"]
    assert '<link rel="next" href="/catalog?cursor=xyz">' in preview["content"]
    assert "next href:" not in preview["content"]
