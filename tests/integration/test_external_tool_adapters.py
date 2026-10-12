from __future__ import annotations

import json
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import ApprovalDecision, ModelRequest, ModelResponse, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.adapters.cdp_browser import CdpChromiumBrowser
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.adapters.sandbox_browser import SandboxedChromiumBrowser
from my_agent.tools.adapters.stdio_mcp import StdioMcpClient
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.mcp import McpCallTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import McpServerDefinition
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.secrets import InMemorySecretResolver, SecretDefinition


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/challenge":
            body = (
                b"<html><head><title>Challenge</title></head><body>"
                b"<script id='anubis_challenge' type='application/json'>{}</script>"
                b"<main>WAITING</main><script>setTimeout(() => {"
                b"document.getElementById('anubis_challenge').remove();"
                b"document.querySelector('main').textContent='CHALLENGE-COMPLETED';"
                b"document.title='Ready';}, 750);</script></body></html>"
            )
        else:
            body = b"<html><body><div id='app'>REAL-BROWSER-CONTENT</div></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", "Wed, 08 Oct 2025 10:00:00 GMT")
        self.send_header('ETag', '"fixture-v1"')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


class _Provider:
    name = "external-tool-integration"

    def __init__(self, call: ToolCall) -> None:
        self.responses = [ModelResponse(tool_calls=[call]), ModelResponse(final_text="done")]

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return self.responses.pop(0)


async def _run_approved_tool(tmp_path: Path, tool: Any, call: ToolCall) -> list[AgentEvent]:
    registry = ToolRegistry([tool])
    runtime = AgentLoop(
        provider=_Provider(call),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
    )
    paused = [event async for event in runtime.start("use tool", model="test", instructions="safe")]
    assert paused[-1].type == EventType.RUN_PAUSED
    state = reduce_run(paused)
    assert state.pending_action_preview is not None
    return [
        event
        async for event in runtime.resume(
            paused[0].run_id,
            ApprovalDecision.APPROVE,
            action_digest=state.pending_action_preview.action_digest,
        )
    ]


@pytest.fixture
def local_page() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.asyncio
async def test_real_web_fetch_reads_local_http_server(local_page: str) -> None:
    result = await HttpxWebClient(
        allow_private_networks=True, allowed_domains=("127.0.0.1",)
    ).fetch(
        local_page,
        timeout_seconds=5,
        max_bytes=100_000,
    )

    assert result.status_code == 200
    assert "REAL-BROWSER-CONTENT" in result.body
    assert result.truncated is False
    assert result.last_modified == "Wed, 08 Oct 2025 10:00:00 GMT"
    assert result.etag == '"fixture-v1"'


@pytest.mark.asyncio
async def test_real_web_fetch_runs_through_policy_and_runtime(
    tmp_path: Path, local_page: str
) -> None:
    events = await _run_approved_tool(
        tmp_path,
        WebFetchTool(HttpxWebClient(allow_private_networks=True, allowed_domains=("127.0.0.1",))),
        ToolCall(call_id="web-real", name="web_fetch", arguments={"url": local_page}),
    )

    assert EventType.TOOL_PROGRESS in [event.type for event in events]
    assert EventType.TOOL_COMPLETED in [event.type for event in events]
    assert events[-1].type == EventType.RUN_COMPLETED


@pytest.mark.asyncio
async def test_real_stdio_mcp_injects_secret_reference_without_echoing_plaintext(
    tmp_path: Path,
) -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "fake_mcp_server.py"
    plaintext = "REAL-FIXTURE-SECRET-VALUE"
    secrets = InMemorySecretResolver(
        [
            SecretDefinition(
                name="fixture-token",
                value=SecretStr(plaintext),
                allowed_tools=["mcp:fixture-secret"],
            )
        ]
    )
    client = StdioMcpClient(LocalProcessSandbox(tmp_path), secrets)
    server = McpServerDefinition(
        name="fixture-secret",
        executable=sys.executable,
        arguments=[str(fixture)],
        environment={"FIXTURE_SECRET": "secret://fixture-token"},
    )

    result = await client.request(
        server,
        method="tools/call",
        params={"name": "secret_status", "arguments": {}},
        context=ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert result["structuredContent"] == {"configured": True, "length": len(plaintext)}
    assert plaintext not in json.dumps(result)


def _browser_executable() -> str | None:
    for name in ("chrome", "chromium", "msedge"):
        if executable := shutil.which(name):
            return executable
    for candidate in (
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


@pytest.mark.skipif(_browser_executable() is None, reason="requires Chrome, Chromium, or Edge")
@pytest.mark.asyncio
async def test_real_headless_browser_renders_local_page(tmp_path: Path, local_page: str) -> None:
    executable = _browser_executable()
    assert executable is not None
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    browser = SandboxedChromiumBrowser(
        LocalProcessSandbox(tmp_path),
        executable,
        allow_private_networks=True,
        allowed_domains=("127.0.0.1",),
    )

    page = await browser.render(local_page, timeout_seconds=30, context=context)

    assert "REAL-BROWSER-CONTENT" in page.html
    assert page.truncated is False


@pytest.mark.skipif(_browser_executable() is None, reason="requires Chrome, Chromium, or Edge")
@pytest.mark.asyncio
async def test_real_cdp_browser_renders_local_page(tmp_path: Path, local_page: str) -> None:
    executable = _browser_executable()
    assert executable is not None
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    browser = CdpChromiumBrowser(
        executable,
        allow_private_networks=True,
        allowed_domains=("127.0.0.1",),
        minimum_settle_seconds=0.25,
    )

    page = await browser.render(local_page, timeout_seconds=15, context=context)
    second_page = await browser.render(local_page, timeout_seconds=15, context=context)

    assert "REAL-BROWSER-CONTENT" in page.html
    assert page.url == local_page
    assert page.truncated is False
    assert "REAL-BROWSER-CONTENT" in second_page.html
    assert second_page.url == local_page


@pytest.mark.skipif(_browser_executable() is None, reason="requires Chrome, Chromium, or Edge")
@pytest.mark.asyncio
async def test_real_cdp_browser_waits_for_security_interstitial(
    tmp_path: Path, local_page: str
) -> None:
    executable = _browser_executable()
    assert executable is not None
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    browser = CdpChromiumBrowser(
        executable,
        allow_private_networks=True,
        allowed_domains=("127.0.0.1",),
        minimum_settle_seconds=0.1,
    )

    page = await browser.render(
        f"{local_page}challenge", timeout_seconds=15, context=context
    )

    assert "CHALLENGE-COMPLETED" in page.html
    assert "id=\"anubis_challenge\"" not in page.html
    assert "id='anubis_challenge'" not in page.html


@pytest.mark.skipif(_browser_executable() is None, reason="requires Chrome, Chromium, or Edge")
@pytest.mark.asyncio
async def test_real_browser_runs_through_policy_and_runtime(
    tmp_path: Path, local_page: str
) -> None:
    executable = _browser_executable()
    assert executable is not None
    browser = BrowserRenderTool(
        SandboxedChromiumBrowser(
            LocalProcessSandbox(tmp_path),
            executable,
            allow_private_networks=True,
            allowed_domains=("127.0.0.1",),
        )
    )
    events = await _run_approved_tool(
        tmp_path,
        browser,
        ToolCall(
            call_id="browser-real",
            name="browser_render",
            arguments={"url": local_page},
        ),
    )

    completed = next(event for event in events if event.type == EventType.TOOL_COMPLETED)
    assert "REAL-BROWSER-CONTENT" in str(completed.payload["output"])
    assert events[-1].type == EventType.RUN_COMPLETED


@pytest.mark.asyncio
async def test_real_stdio_mcp_supports_current_and_legacy_protocols(tmp_path: Path) -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "fake_mcp_server.py"
    client = StdioMcpClient(LocalProcessSandbox(tmp_path))
    server = McpServerDefinition(
        name="fixture",
        executable=sys.executable,
        arguments=[str(fixture)],
    )
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    listing = await client.request(
        server,
        method="tools/list",
        params={},
        context=context,
    )
    result = await client.request(
        server,
        method="tools/call",
        params={"name": "add", "arguments": {"a": 20, "b": 22}},
        context=context,
    )
    legacy_listing = await client.request(
        server.model_copy(update={"protocol_version": "2025-11-25"}),
        method="tools/list",
        params={},
        context=context,
    )

    assert listing["tools"][0]["name"] == "add"
    assert legacy_listing["tools"][0]["name"] == "add"
    assert result["structuredContent"]["total"] == 42

    events = await _run_approved_tool(
        tmp_path,
        McpCallTool(client, [server]),
        ToolCall(
            call_id="mcp-real",
            name="mcp_call",
            arguments={
                "server": "fixture",
                "tool": "add",
                "arguments": {"a": 20, "b": 22},
            },
        ),
    )
    completed = next(event for event in events if event.type == EventType.TOOL_COMPLETED)
    assert '"total": 42' in str(completed.payload["output"])
    assert events[-1].type == EventType.RUN_COMPLETED
