from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from my_agent.domain.models import RiskLevel, ToolSideEffect
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.adapters.sandbox_browser import SandboxedChromiumBrowser
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.mcp import McpCallTool, McpListToolsTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.external_protocol import (
    BrowserPage,
    McpServerDefinition,
    WebFetchResult,
)
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext


class _Browser:
    async def render(
        self,
        url: str,
        *,
        timeout_seconds: float,
        context: ToolExecutionContext,
    ) -> BrowserPage:
        del timeout_seconds, context
        return BrowserPage(url=url, html="<p>rendered</p>")


class _Mcp:
    async def request(
        self,
        server: McpServerDefinition,
        *,
        method: str,
        params: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        del context
        return {"server": server.name, "method": method, "params": params}


class _UnusedSandbox:
    async def execute(self, request: CommandRequest) -> CommandResult:
        del request
        raise AssertionError("invalid target must fail before sandbox execution")


@pytest.mark.asyncio
async def test_httpx_web_client_bounds_body_and_validates_redirects() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "/body"})
        return httpx.Response(200, content=b"0123456789", headers={"content-type": "text/plain"})

    client = HttpxWebClient(
        allow_private_networks=True,
        allowed_domains=("test.local",),
        transport=httpx.MockTransport(handler),
    )
    result = await client.fetch("http://test.local/redirect", timeout_seconds=1, max_bytes=5)

    assert result.status_code == 200
    assert result.body == "01234"
    assert result.truncated is True
    with pytest.raises(ValueError, match="Credentials"):
        await client.fetch("http://user:secret@test.local/", timeout_seconds=1, max_bytes=10)
    with pytest.raises(PermissionError, match="cannot follow redirects"):
        await client.fetch(
            "http://test.local/redirect",
            timeout_seconds=1,
            max_bytes=10,
            headers={"Authorization": "test-secret"},
        )


@pytest.mark.asyncio
async def test_private_network_is_blocked_by_default() -> None:
    with pytest.raises(PermissionError, match="non-public"):
        await validate_network_target(
            "http://127.0.0.1:8080/private",
            allow_private_networks=False,
            allowed_domains=("127.0.0.1",),
        )


@pytest.mark.asyncio
async def test_external_tool_contracts_are_conservative_and_server_allowlisted(
    tmp_path: Path,
) -> None:
    class _Web:
        async def fetch(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            del self, timeout_seconds, max_bytes, headers
            return WebFetchResult(url=url, status_code=200, content_type="text/plain", body="ok")

    server = McpServerDefinition(name="fixture", executable="python")
    web = WebFetchTool(_Web())
    browser = BrowserRenderTool(_Browser())
    listing = McpListToolsTool(_Mcp(), [server])
    call = McpCallTool(_Mcp(), [server])
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    assert web.spec.risk_level == RiskLevel.R2_EXTERNAL_OR_COMMAND
    assert web.spec.side_effect_type == ToolSideEffect.NETWORK_READ
    assert browser.spec.side_effect_type == ToolSideEffect.BROWSER
    assert listing.spec.side_effect_type == ToolSideEffect.MCP
    assert (await web.execute({"url": "https://example.test"}, context))["body"] == "ok"
    assert (await browser.execute({"url": "https://example.test"}, context))["html"]
    assert (await listing.execute({"server": "fixture"}, context))["method"] == "tools/list"
    called = await call.execute(
        {"server": "fixture", "tool": "add", "arguments": {"a": 1, "b": 2}},
        context,
    )
    assert called["params"]["name"] == "add"
    with pytest.raises(ValueError, match="not configured"):
        await call.execute({"server": "unknown", "tool": "add"}, context)


@pytest.mark.asyncio
async def test_browser_rejects_non_http_target_before_sandbox(tmp_path: Path) -> None:
    browser = SandboxedChromiumBrowser(
        _UnusedSandbox(), "browser", allowed_domains=("example.com",)
    )

    with pytest.raises(ValueError, match="http"):
        await browser.render(
            "file:///private.txt",
            timeout_seconds=1,
            context=ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
