from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.domain.models import ToolCall
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError
from my_agent.tools.external_protocol import BrowserPage
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class Browser:
    def __init__(self, page: BrowserPage) -> None:
        self.page = page

    async def render(
        self,
        url: str,
        *,
        timeout_seconds: float,
        context: ToolExecutionContext,
    ) -> BrowserPage:
        return self.page


@pytest.mark.parametrize(
    "url",
    [
        "chrome-error://chromewebdata/",
        "edge-error://edgewebdata/",
        "about:blank",
    ],
)
async def test_browser_internal_page_is_not_a_successful_fetch(tmp_path: Path, url: str) -> None:
    tool = BrowserRenderTool(
        Browser(
            BrowserPage(
                url=url,
                html="<h1>SECRET ERR_CONNECTION_RESET</h1>",
            )
        )
    )
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute_with_artifacts(
            ToolCall(
                call_id="failed-nav",
                name="browser_render",
                arguments={"url": "https://example.org/catalog"},
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert "connection_failed" in caught.value.public_summary
    assert "SECRET" not in caught.value.public_summary
    assert caught.value.source_response is not None
    evidence = json.loads(caught.value.source_response.excerpt)
    assert evidence["returned_url"] == url
    assert evidence["html"] == "<h1>SECRET ERR_CONNECTION_RESET</h1>"


@pytest.mark.parametrize("url", ["https://example.org/catalog", "http://example.org/catalog"])
async def test_http_document_is_preserved_without_claiming_content_correctness(
    tmp_path: Path,
    url: str,
) -> None:
    html = "<h1>Are you a robot?</h1><p>A page can describe a challenge.</p>"
    tool = BrowserRenderTool(Browser(BrowserPage(url=url, html=html)))
    output = await DefaultToolExecutor(ToolRegistry([tool])).execute(
        ToolCall(
            call_id="http-page",
            name="browser_render",
            arguments={"url": "https://example.org/catalog"},
        ),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert json.loads(output)["html"] == html
    assert "inspect its content" in tool.spec.description


async def test_render_source_limit_keeps_partial_body_and_stderr(tmp_path: Path) -> None:
    tool = BrowserRenderTool(
        Browser(
            BrowserPage(
                url="https://example.org/catalog",
                html="captured partial body",
                stderr="original browser diagnostic",
                truncated=True,
            )
        )
    )
    with pytest.raises(ToolExecutionError) as caught:
        await DefaultToolExecutor(ToolRegistry([tool])).execute(
            ToolCall(
                call_id="source-limit",
                name="browser_render",
                arguments={"url": "https://example.org/catalog"},
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert "not local display pagination" in caught.value.public_summary
    assert caught.value.source_response and caught.value.source_response.truncated
    diagnostics = json.loads(caught.value.source_response.excerpt)
    assert diagnostics["html"] == "captured partial body"
    assert diagnostics["stderr"] == "original browser diagnostic"
