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
from PIL import Image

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
        if self.path in {"/media", "/delayed-media"}:
            media_html = b"""
                <html><head><title>Local media fixture</title></head><body>
                <video id="video" width="320" height="240" muted controls></video>
                <script>
                (async()=>{
                  const canvas=document.createElement('canvas');
                  canvas.width=320;canvas.height=240;
                  const context=canvas.getContext('2d');
                  let frame=0;
                  const paint=setInterval(()=>{
                    context.fillStyle=frame++<15?'red':'blue';
                    context.fillRect(0,0,320,240);
                  },50);
                  const recorder=new MediaRecorder(
                    canvas.captureStream(20),{mimeType:'video/webm'});
                  const chunks=[];
                  recorder.ondataavailable=e=>chunks.push(e.data);
                  recorder.onstop=()=>{
                    clearInterval(paint);
                    document.querySelector('video').src=URL.createObjectURL(
                      new Blob(chunks,{type:'video/webm'}));
                  };
                  recorder.start();setTimeout(()=>recorder.stop(),2000);
                })();
                </script></body></html>
            """
            if self.path == "/delayed-media":
                media_html = media_html.replace(
                    b'<video id="video" width="320" height="240" muted controls></video>',
                    b"",
                ).replace(
                    b"(async()=>{",
                    b"""(async()=>{
                  await new Promise(resolve=>setTimeout(resolve,1800));
                  document.body.insertAdjacentHTML('beforeend',
                    '<video id="video" width="320" height="240" muted controls></video>');
                """,
                )
            self._respond(HTTPStatus.OK, "text/html; charset=utf-8", media_html)
            return
        if self.path == "/empty-media":
            self._respond(HTTPStatus.OK, "text/html", b"<video></video>")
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
    assert result["path"] == "downloads/evidence.txt"
    downloaded = await asyncio.to_thread(
        (tmp_path / str(result["path"])).read_text, encoding="utf-8"
    )
    profiles = await asyncio.to_thread(
        lambda: list((tmp_path / ".my-agent" / "browser-actions").glob("*"))
    )
    assert downloaded == "BROWSER-DOWNLOAD-VERIFIED"
    assert profiles == []


@pytest.mark.skipif(
    _browser_executable() is None or shutil.which("node") is None,
    reason="requires Chrome/Edge and Node 22+",
)
@pytest.mark.asyncio
async def test_real_browser_captures_workspace_screenshot(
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
                {"action": "wait", "wait_ms": 100},
                {"action": "screenshot", "destination": "frames/page.png"},
            ],
        },
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert result["path"] == "frames/page.png"
    screenshot = tmp_path / str(result["path"])
    assert screenshot.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.skipif(
    _browser_executable() is None or shutil.which("node") is None,
    reason="requires Chrome/Edge and Node 22+",
)
@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [0.0, 1.0, 30.0])
async def test_real_browser_verifies_seek_time_before_screenshot(
    tmp_path: Path, interaction_page: str, seconds: float
) -> None:
    browser, node = _browser_executable(), shutil.which("node")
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
    arguments = {
        "url": interaction_page + "media",
        "steps": [
            {"action": "wait", "wait_ms": 3000},
            {"action": "seek", "selector": "video", "time_seconds": seconds},
            {"action": "screenshot", "destination": "frames/media.png"},
        ],
    }
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    if seconds > 2:
        with pytest.raises(RuntimeError, match="MEDIA_TIME_OUT_OF_RANGE"):
            await tool.execute(arguments, context)
        assert not (tmp_path / "frames/media.png").exists()
        return
    result = await tool.execute(arguments, context)
    observation = result["media_observations"][0]
    assert observation["requested_seconds"] == seconds
    assert observation["frame_time_seconds"] <= seconds < observation["frame_end_seconds"]
    assert (
        observation["frame_time_seconds"]
        <= observation["actual_seconds"]
        < observation["frame_end_seconds"]
    )
    assert observation["verification"] == "frame_interval"
    assert observation["screenshot_verified"] is True
    assert observation["ready_state"] >= 2
    assert (tmp_path / "frames/media.png").is_file()
    with Image.open(tmp_path / "frames/media.png") as image:
        red, green, blue = image.convert("RGB").getpixel((100, 100))
    assert green < 20
    if seconds == 0:
        assert red > 230 and blue < 20
    else:
        assert blue > 230 and red < 20


@pytest.mark.skipif(
    _browser_executable() is None or shutil.which("node") is None,
    reason="requires Chrome/Edge and Node 22+",
)
@pytest.mark.asyncio
async def test_real_browser_waits_for_delayed_media_element(
    tmp_path: Path,
    interaction_page: str,
) -> None:
    browser, node = _browser_executable(), shutil.which("node")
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
            "url": interaction_page + "delayed-media",
            "steps": [
                {"action": "seek", "selector": "video", "time_seconds": 0},
                {"action": "screenshot", "destination": "delayed.png"},
            ],
        },
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert result["media_observations"][0]["ready_state"] >= 2
    assert (tmp_path / "delayed.png").is_file()
