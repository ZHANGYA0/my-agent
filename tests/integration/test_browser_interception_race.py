"""Real Chromium cancellation: an obsolete interception must not kill the page."""

from __future__ import annotations

import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.protocol import ToolExecutionContext
from tests.integration.test_browser_interaction import (
    _browser_executable,  # pyright: ignore[reportPrivateUsage]
)


class CancelBeforeContinueSandbox(LocalProcessSandbox):
    def __init__(self, workspace: Path, *, old_behavior: bool) -> None:
        super().__init__(workspace)
        self.old_behavior = old_behavior

    async def execute(self, request: CommandRequest) -> CommandResult:
        script = request.stdin or ""
        anchor = "  const requestUrl = message.params.request.url;"
        assert script.count(anchor) == 1
        script = script.replace(
            anchor,
            anchor
            + """
  if(requestUrl.endsWith('/cancel-me')) {
    await client.send('Fetch.failRequest',{
      requestId:message.params.requestId,errorReason:'Aborted'});
  }
""",
        )
        if self.old_behavior:
            # Same real canceled request, but retain the pre-fix fatal behavior.
            anchor = (
                "&& ['Fetch.continueRequest','Fetch.failRequest']"
                ".includes(error.protocolMethod)) return;"
            )
            assert script.count(anchor) == 1
            script = script.replace(anchor, "&& false) return;")
        return await super().execute(request.model_copy(update={"stdin": script}))


@pytest.fixture
def cancellation_page():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = (
                b"<html><title>Cancellation control</title><body>PAGE-STILL-ALIVE"
                b"<script>fetch('/cancel-me').catch(()=>{"
                b"document.body.dataset.canceled='yes';});</script></body></html>"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.skipif(
    _browser_executable() is None or shutil.which("node") is None,
    reason="requires Chromium and Node",
)
@pytest.mark.parametrize("old_behavior", [True, False])
@pytest.mark.asyncio
async def test_real_canceled_interception_before_continue(
    tmp_path: Path,
    cancellation_page: str,
    old_behavior: bool,
) -> None:
    browser, node = _browser_executable(), shutil.which("node")
    assert browser and node
    tool = BrowserInteractTool(
        SandboxedChromiumInteraction(
            CancelBeforeContinueSandbox(tmp_path, old_behavior=old_behavior),
            browser,
            node,
            allow_private_networks=True,
            allowed_domains=("127.0.0.1",),
        )
    )
    arguments = {
        "url": cancellation_page,
        "timeout_seconds": 30,
        "steps": [
            {"action": "wait", "wait_ms": 2000},
            {"action": "screenshot", "destination": "page.png"},
        ],
    }
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    if old_behavior:
        with pytest.raises(RuntimeError, match="BROWSER_ACTION_FAILED"):
            await tool.execute(arguments, context)
        assert not (tmp_path / "page.png").exists()
    else:
        result = await tool.execute(arguments, context)
        assert result["title"] == "Cancellation control"
        assert 'data-canceled="yes"' in result["html"]
        assert result["path"] == "page.png"
        assert (tmp_path / "page.png").is_file()
