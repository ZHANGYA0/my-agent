from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from pypdf import PdfWriter

from my_agent.domain.models import RiskLevel, ToolSideEffect
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.adapters.sandbox_browser import SandboxedChromiumBrowser
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.builtin.mcp import McpCallTool, McpListToolsTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.external_protocol import (
    BrowserInteractionResult,
    BrowserInteractionStep,
    BrowserPage,
    McpServerDefinition,
    WebFetchResult,
)
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.secrets import InMemorySecretResolver, SecretDefinition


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


class _InteractiveBrowser:
    def __init__(self) -> None:
        self.steps: list[BrowserInteractionStep] = []

    async def interact(
        self,
        url: str,
        steps: list[BrowserInteractionStep],
        *,
        timeout_seconds: float,
        max_bytes: int,
        context: ToolExecutionContext,
    ) -> BrowserInteractionResult:
        del timeout_seconds, max_bytes, context
        self.steps = steps
        return BrowserInteractionResult(url=url, title="done", html="<p>done</p>")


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


def test_browser_action_enum_declares_type_without_changing_allowed_actions() -> None:
    spec = BrowserInteractTool(_InteractiveBrowser()).spec
    action = spec.input_schema["properties"]["steps"]["items"]["properties"]["action"]
    assert action == {
        "type": "string",
        "enum": ["fill", "click", "submit", "wait", "download", "seek", "screenshot"],
    }
    assert spec.risk_level == RiskLevel.R2_EXTERNAL_OR_COMMAND


class _UnusedSandbox:
    async def execute(self, request: CommandRequest) -> CommandResult:
        del request
        raise AssertionError("invalid target must fail before sandbox execution")


class _EchoBrowserSandbox:
    def __init__(self, plaintext: str) -> None:
        self.plaintext = plaintext
        self.request: CommandRequest | None = None

    def workspace_path(self, path: Path) -> str:
        return str(path)

    async def execute(self, request: CommandRequest) -> CommandResult:
        self.request = request
        return CommandResult(
            exit_code=0,
            stdout=json.dumps(
                {
                    "url": f"https://example.test/result?q={self.plaintext}",
                    "title": f"Result {self.plaintext}",
                    "html": f"<p>{self.plaintext}</p>",
                }
            ),
            stderr="",
        )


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
async def test_httpx_web_client_extracts_bounded_pdf_without_workspace_write() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    stream = io.BytesIO()
    writer.write(stream)
    pdf = stream.getvalue()

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/script.pdf"
        return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})

    client = HttpxWebClient(
        allow_private_networks=True,
        allowed_domains=("test.local",),
        transport=httpx.MockTransport(handler),
    )
    result = await client.fetch(
        "https://test.local/script.pdf", timeout_seconds=1, max_bytes=len(pdf) + 1
    )
    assert result.body == "Page 1:\n"
    assert result.content_type == "application/pdf"
    assert result.truncated is False
    with pytest.raises(ValueError, match="higher bound"):
        await client.fetch("https://test.local/script.pdf", timeout_seconds=1, max_bytes=32)


@pytest.mark.asyncio
async def test_long_web_pdf_suggests_existing_paginated_local_workflow() -> None:
    writer = PdfWriter()
    for _ in range(101):
        writer.add_blank_page(width=100, height=100)
    stream = io.BytesIO()
    writer.write(stream)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=stream.getvalue(), headers={"content-type": "application/pdf"}
        )

    client = HttpxWebClient(
        allow_private_networks=True,
        allowed_domains=("test.local",),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ValueError, match=r"web_download.*inspect_file.*search_workspace_text"):
        await client.fetch(
            "https://test.local/catalogue.pdf", timeout_seconds=1, max_bytes=1_000_000
        )


@pytest.mark.asyncio
async def test_web_fetch_preserves_network_denial_diagnostics(tmp_path: Path) -> None:
    class BlockedWeb:
        async def fetch(self, *args: object, **kwargs: object) -> WebFetchResult:
            del args, kwargs
            await validate_network_target(
                "http://127.0.0.1/document.pdf",
                allow_private_networks=False,
                allowed_domains=("*",),
            )
            raise AssertionError("Expected local policy denial")

    tool = WebFetchTool(BlockedWeb())
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    with pytest.raises(PermissionError, match="allow_private_network_tools=false") as caught:
        await tool.execute({"url": "https://example.org/document.pdf"}, context)
    assert "127.0.0.1/document.pdf" in caught.value.source_response.excerpt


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


@pytest.mark.asyncio
async def test_browser_interaction_contract_rejects_unsafe_or_ambiguous_steps(
    tmp_path: Path,
) -> None:
    backend = _InteractiveBrowser()
    tool = BrowserInteractTool(backend)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    result = await tool.execute(
        {
            "url": "https://example.test/form",
            "steps": [{"action": "fill", "selector": "#name", "value": "safe"}],
        },
        context,
    )

    assert result["title"] == "done"
    assert backend.steps[0].value == "safe"
    assert tool.spec.risk_level == RiskLevel.R2_EXTERNAL_OR_COMMAND
    assert "browser:interact" in tool.spec.resource_scopes
    with pytest.raises(PermissionError, match="Payment and CAPTCHA"):
        await tool.execute(
            {
                "url": "https://example.test/checkout",
                "steps": [{"action": "click", "selector": "#pay"}],
            },
            context,
        )
    with pytest.raises(ValueError, match="selector"):
        await tool.execute(
            {"url": "https://example.test", "steps": [{"action": "click"}]},
            context,
        )
    with pytest.raises(ValueError, match="Only one"):
        await tool.execute(
            {
                "url": "https://example.test",
                "steps": [
                    {"action": "download", "selector": "#one", "destination": "one.txt"},
                    {"action": "download", "selector": "#two", "destination": "two.txt"},
                ],
            },
            context,
        )
    with pytest.raises(ValueError, match="time_seconds"):
        await tool.execute(
            {
                "url": "https://example.test/video",
                "steps": [{"action": "seek", "selector": "video"}],
            },
            context,
        )
    with pytest.raises(ValueError, match=r"\.png"):
        await tool.execute(
            {
                "url": "https://example.test/video",
                "steps": [{"action": "screenshot", "destination": "frame.jpg"}],
            },
            context,
        )


@pytest.mark.asyncio
async def test_browser_interaction_resolves_secret_only_at_execution_boundary(
    tmp_path: Path,
) -> None:
    backend = _InteractiveBrowser()
    plaintext = "not-for-events-or-previews"
    tool = BrowserInteractTool(
        backend,
        InMemorySecretResolver(
            [
                SecretDefinition(
                    name="test-login",
                    value=SecretStr(plaintext),
                    allowed_tools=["browser_interact"],
                    allowed_domains=["example.test"],
                )
            ]
        ),
    )
    arguments: dict[str, Any] = {
        "url": "https://example.test/login",
        "steps": [{"action": "fill", "selector": "#password", "value": "secret://test-login"}],
    }

    result = await tool.execute(
        arguments,
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert backend.steps[0].value == plaintext
    assert backend.steps[0].sensitive_value is True
    assert arguments["steps"][0]["value"] == "secret://test-login"
    assert plaintext not in str(arguments)
    assert plaintext not in str(result)


@pytest.mark.asyncio
async def test_browser_download_rejects_escape_and_overwrite_before_sandbox(
    tmp_path: Path,
) -> None:
    backend = SandboxedChromiumInteraction(
        _UnusedSandbox(),
        "browser",
        "node",
        allow_private_networks=True,
        allowed_domains=("127.0.0.1",),
    )
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    with pytest.raises(PermissionError, match="escapes workspace"):
        await backend.interact(
            "http://127.0.0.1/",
            [
                BrowserInteractionStep(
                    action="download",
                    selector="#file",
                    destination="../outside.txt",
                )
            ],
            timeout_seconds=5,
            max_bytes=1_024,
            context=context,
        )

    existing = tmp_path / "existing.txt"
    existing.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError, match="already exists"):
        await backend.interact(
            "http://127.0.0.1/",
            [
                BrowserInteractionStep(
                    action="download",
                    selector="#file",
                    destination="existing.txt",
                )
            ],
            timeout_seconds=5,
            max_bytes=1_024,
            context=context,
        )

    assert existing.read_text(encoding="utf-8") == "keep"
    assert not (tmp_path / ".my-agent" / "browser-actions").exists()


@pytest.mark.asyncio
async def test_browser_backend_redacts_secret_echo_from_page_result(tmp_path: Path) -> None:
    plaintext = "browser-secret-value"
    sandbox = _EchoBrowserSandbox(plaintext)
    backend = SandboxedChromiumInteraction(
        sandbox,
        "browser",
        "node",
        allow_private_networks=True,
        allowed_domains=("127.0.0.1",),
    )

    result = await backend.interact(
        "http://127.0.0.1/",
        [
            BrowserInteractionStep(
                action="fill",
                selector="#password",
                value=plaintext,
                sensitive_value=True,
            )
        ],
        timeout_seconds=5,
        max_bytes=1_024,
        context=ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert plaintext not in result.model_dump_json()
    assert "[REDACTED]" in result.html
    assert sandbox.request is not None
    assert plaintext not in " ".join(sandbox.request.arguments)
    assert plaintext not in (sandbox.request.stdin or "")
    assert list((tmp_path / ".my-agent" / "browser-actions").glob("*")) == []
