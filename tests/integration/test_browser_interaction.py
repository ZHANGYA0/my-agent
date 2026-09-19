from __future__ import annotations

import asyncio
import shutil
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.protocol import ToolExecutionContext


class _InteractionHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/":
            self._respond(
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                (
                    b"<html><head><title>Form</title></head><body>"
                    b"<form id='form' action='/submitted' method='get'>"
                    b"<input id='name' name='name'><button type='submit'>Send</button>"
                    b"</form></body></html>"
                ),
            )
            return
        if self.path == "/submitted?name=ALPHA":
            self._respond(
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                (
                    b"<html><head><title>Submitted</title></head><body>"
                    b"<p>SUBMITTED-ALPHA</p><a id='download' href='/evidence.txt' "
                    b"download='evidence.txt'>Download</a></body></html>"
                ),
            )
            return
        if self.path == "/evidence.txt":
            self._respond(
                HTTPStatus.OK,
                "text/plain; charset=utf-8",
                b"BROWSER-DOWNLOAD-VERIFIED",
            )
            return
        self._respond(HTTPStatus.NOT_FOUND, "text/plain", b"not found")

    def log_message(self, format: str, *args: Any) -> None:
        del format, args

    def _respond(self, status: HTTPStatus, content_type: str, content: bytes) -> None:
        self.send_response(status.value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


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


@pytest.fixture
def interaction_page() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _InteractionHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.skipif(
    _browser_executable() is None or shutil.which("node") is None,
    reason="requires Chrome/Edge and Node 22+",
)
@pytest.mark.asyncio
async def test_real_browser_fills_submits_and_downloads_in_sandbox(
    tmp_path: Path,
    interaction_page: str,
) -> None:
    browser = _browser_executable()
    node = shutil.which("node")
    assert browser is not None and node is not None
    tool = BrowserInteractTool(
        SandboxedChromiumInteraction(
            LocalProcessSandbox(tmp_path),
            browser,
            node,
            allow_private_networks=True,
            allowed_domains=("127.0.0.1",),
        )
    )

    result = await tool.execute(
        {
            "url": interaction_page,
            "steps": [
                {"action": "fill", "selector": "#name", "value": "ALPHA"},
                {"action": "submit", "selector": "#form", "wait_ms": 1_000},
                {
                    "action": "download",
                    "selector": "#download",
                    "destination": "downloads/evidence.txt",
                },
            ],
        },
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert result["title"] == "Submitted"
    assert "SUBMITTED-ALPHA" in result["html"]
    downloaded = await asyncio.to_thread(Path(str(result["path"])).read_text, encoding="utf-8")
    profiles = await asyncio.to_thread(
        lambda: list((tmp_path / ".my-agent" / "browser-actions").glob("*"))
    )
    assert downloaded == "BROWSER-DOWNLOAD-VERIFIED"
    assert profiles == []
