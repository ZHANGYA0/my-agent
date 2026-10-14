"""Known frame timestamps and pixels, independent of benchmark answers."""
from __future__ import annotations

import asyncio
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4

import pytest
from PIL import Image

from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.protocol import ToolExecutionContext
from tests.integration.test_browser_interaction import _browser_executable


@pytest.fixture(scope="module")
def exact_frame_page(tmp_path_factory: pytest.TempPathFactory):
    cv2 = pytest.importorskip("cv2", reason="fixture video generation requires OpenCV")
    np = pytest.importorskip("numpy")
    directory = tmp_path_factory.mktemp("exact-frame-fixture")
    video = directory / "frames.webm"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"VP80"), 10, (320, 240))
    assert writer.isOpened(), "VP8 encoder required for deterministic fixture"
    for index in range(40):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[:, :] = (0, 0, 255) if index % 2 == 0 else (255, 0, 0)
        writer.write(frame)
    writer.release()
    body = video.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            start, end = 0, len(body) - 1
            is_video = self.path == "/frames.webm"
            range_header = self.headers.get("Range") if is_video else None
            if range_header:
                first, last = range_header.removeprefix("bytes=").split("-", 1)
                start = int(first)
                end = min(int(last), end) if last else end
            content = body if self.path == "/frames.webm" else (
                b"<html><title>Exact frame test</title><body style='margin:0'>"
                b"<video width='320' height='240' preload='auto' muted src='/frames.webm'>"
                b"</video></body></html>"
            )
            if is_video:
                content = body[start:end + 1]
            self.send_response(206 if range_header else 200)
            if self.path == "/unsupported":
                content += (
                    b"<script>HTMLVideoElement.prototype.requestVideoFrameCallback=undefined</script>"
                )
            self.send_header("Content-Type", "video/webm" if is_video else "text/html")
            if is_video:
                self.send_header("Accept-Ranges", "bytes")
            if range_header:
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.skipif(_browser_executable() is None or shutil.which("node") is None,
                    reason="requires Chromium and Node")
@pytest.mark.parametrize(("seconds", "expected_index"), [
    (0, 0), (0.099, 0), (0.1, 1), (0.101, 1), (1.0, 10), (1.05, 10), (3.95, 39),
])
@pytest.mark.asyncio
async def test_exact_frame_interval_and_pixels(tmp_path, exact_frame_page, seconds, expected_index):
    browser, node = _browser_executable(), shutil.which("node")
    assert browser and node
    sandbox = LocalProcessSandbox(tmp_path)
    tool = BrowserInteractTool(SandboxedChromiumInteraction(
        sandbox, browser, node, allow_private_networks=True, allowed_domains=("127.0.0.1",),
    ))
    result = await tool.execute({
        "url": exact_frame_page, "timeout_seconds": 60,
        "steps": [
            {"action": "seek", "selector": "video", "time_seconds": seconds},
            {"action": "screenshot", "destination": "frame.png"},
        ],
    }, ToolExecutionContext(run_id=uuid4(), workspace=tmp_path))
    observation = result["media_observations"][0]
    assert observation["actual_seconds"] == pytest.approx(seconds, abs=1e-6)
    assert observation["frame_time_seconds"] == pytest.approx(expected_index / 10, abs=1e-6)
    assert observation["frame_end_seconds"] == pytest.approx((expected_index + 1) / 10, abs=1e-6)
    assert observation["frame_time_seconds"] <= seconds < observation["frame_end_seconds"]
    assert observation["verification"] == "frame_interval"
    assert observation["screenshot_verified"] is True
    with Image.open(tmp_path / str(result["path"])) as screenshot:
        red, green, blue = screenshot.convert("RGB").getpixel((100, 100))
    assert green < 20
    assert (red > 230 and blue < 20) if expected_index % 2 == 0 else (blue > 230 and red < 20)
    # Keep machine-readable observations with the test's actual screenshot.
    await asyncio.to_thread((tmp_path / "observation.json").write_text,
                            json.dumps(observation, indent=2), encoding="utf-8")


class ChangedDuringCaptureSandbox(LocalProcessSandbox):
    def __init__(self, workspace, *, after_capture: bool):
        super().__init__(workspace)
        self.after_capture = after_capture

    async def execute(self, request: CommandRequest) -> CommandResult:
        anchor = (
            "        await verifyCapture();\n        await writeFile(config.screenshotDestination"
            if self.after_capture else
            "        await verifyCapture();\n        const shot ="
        )
        script = request.stdin or ""
        assert script.count(anchor) == 1
        mutation = (
            "        await evaluate(page, `document.querySelector('video').currentTime=0.2`);\n"
        )
        script = script.replace(anchor, mutation + anchor)
        return await super().execute(request.model_copy(update={"stdin": script}))


class StaleInitialFrameSandbox(LocalProcessSandbox):
    async def execute(self, request: CommandRequest) -> CommandResult:
        # Simulate the older queued frame callback observed on local MediaRecorder
        # video. The subsequent predecessor observations and pixels are genuine.
        script = request.stdin or ""
        anchor = "frameTime=await seekFrame(${seconds});"
        assert script.count(anchor) == 1
        script = script.replace(anchor, "frameTime=(await seekFrame(${seconds}))-0.1;")
        return await super().execute(request.model_copy(update={"stdin": script}))


@pytest.mark.skipif(_browser_executable() is None or shutil.which("node") is None,
                    reason="requires Chromium and Node")
@pytest.mark.asyncio
async def test_stale_initial_frame_is_refined_and_pixels_still_match(tmp_path, exact_frame_page):
    browser, node = _browser_executable(), shutil.which("node")
    assert browser and node
    tool = BrowserInteractTool(SandboxedChromiumInteraction(
        StaleInitialFrameSandbox(tmp_path), browser, node,
        allow_private_networks=True, allowed_domains=("127.0.0.1",),
    ))
    result = await tool.execute({
        "url": exact_frame_page, "timeout_seconds": 60,
        "steps": [
            {"action": "seek", "selector": "video", "time_seconds": 1.05},
            {"action": "screenshot", "destination": "frame.png"},
        ],
    }, ToolExecutionContext(run_id=uuid4(), workspace=tmp_path))
    observation = result["media_observations"][0]
    assert observation["actual_seconds"] == pytest.approx(1.05, abs=1e-6)
    assert observation["frame_time_seconds"] == pytest.approx(1.0, abs=1e-6)
    assert observation["frame_end_seconds"] == pytest.approx(1.1, abs=1e-6)
    assert observation["screenshot_verified"] is True
    with Image.open(tmp_path / "frame.png") as screenshot:
        red, green, blue = screenshot.convert("RGB").getpixel((100, 100))
    assert red > 230 and green < 20 and blue < 20


class RoundedBoundarySandbox(LocalProcessSandbox):
    async def execute(self, request: CommandRequest) -> CommandResult:
        script = request.stdin or ""
        anchor = "el.currentTime=position;"
        assert script.count(anchor) == 1
        # Model a decoder clock that lands 1us below an exact frame boundary.
        script = script.replace(
            anchor,
            "el.currentTime=position===${seconds}?position-0.000001:position;",
        )
        return await super().execute(request.model_copy(update={"stdin": script}))


@pytest.mark.skipif(_browser_executable() is None or shutil.which("node") is None,
                    reason="requires Chromium and Node")
@pytest.mark.asyncio
async def test_decoder_clock_boundary_keeps_exact_requested_frame(tmp_path, exact_frame_page):
    browser, node = _browser_executable(), shutil.which("node")
    assert browser and node
    tool = BrowserInteractTool(SandboxedChromiumInteraction(
        RoundedBoundarySandbox(tmp_path), browser, node,
        allow_private_networks=True, allowed_domains=("127.0.0.1",),
    ))
    result = await tool.execute({
        "url": exact_frame_page, "timeout_seconds": 60,
        "steps": [
            {"action": "seek", "selector": "video", "time_seconds": 1.0},
            {"action": "screenshot", "destination": "frame.png"},
        ],
    }, ToolExecutionContext(run_id=uuid4(), workspace=tmp_path))
    observation = result["media_observations"][0]
    assert observation["requested_seconds"] == 1.0
    # The original target remains exactly 1.0. Decoder clock recovery may use
    # the interior of THAT same frame, never the preceding/following frame.
    assert (observation["frame_time_seconds"] <= observation["actual_seconds"]
            < observation["frame_end_seconds"])
    assert observation["frame_time_seconds"] == pytest.approx(1.0, abs=1e-6)
    assert observation["frame_end_seconds"] == pytest.approx(1.1, abs=1e-6)
    assert observation["screenshot_verified"] is True
    with Image.open(tmp_path / "frame.png") as screenshot:
        red, green, blue = screenshot.convert("RGB").getpixel((100, 100))
    assert red > 230 and green < 20 and blue < 20


@pytest.mark.skipif(_browser_executable() is None or shutil.which("node") is None,
                    reason="requires Chromium and Node")
@pytest.mark.parametrize("mode", ["end", "unsupported", "before", "after", "seek_only"])
@pytest.mark.asyncio
async def test_exact_frame_fail_closed_and_seek_only(tmp_path, exact_frame_page, mode):
    browser, node = _browser_executable(), shutil.which("node")
    assert browser and node
    sandbox = (
        ChangedDuringCaptureSandbox(tmp_path, after_capture=mode == "after")
        if mode in {"before", "after"} else LocalProcessSandbox(tmp_path)
    )
    tool = BrowserInteractTool(SandboxedChromiumInteraction(
        sandbox, browser, node, allow_private_networks=True, allowed_domains=("127.0.0.1",),
    ))
    arguments = {
        "url": exact_frame_page + ("unsupported" if mode == "unsupported" else ""),
        "steps": [
            {"action": "seek", "selector": "video", "time_seconds": 4 if mode == "end" else 1.05},
        ],
    }
    if mode != "seek_only":
        arguments["steps"].append({"action": "screenshot", "destination": "frame.png"})
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    if mode == "seek_only":
        result = await tool.execute(arguments, context)
        assert result["media_observations"][0]["verification"] == "frame_interval"
        assert result["media_observations"][0]["screenshot_verified"] is False
    else:
        code = {
            "end": "MEDIA_TIME_OUT_OF_RANGE", "unsupported": "MEDIA_FRAME_TIMEOUT",
            "before": "MEDIA_POSITION_MISMATCH", "after": "MEDIA_POSITION_MISMATCH",
        }[mode]
        with pytest.raises(RuntimeError, match=code):
            await tool.execute(arguments, context)
    assert not (tmp_path / "frame.png").exists()
