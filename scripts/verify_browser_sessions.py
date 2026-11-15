# ruff: noqa: ASYNC240
"""Reproducible real-Chromium local comparison; no model calls or credentials."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from websockets.asyncio.client import connect  # noqa: E402

from my_agent.sandbox.local import LocalProcessSandbox  # noqa: E402
from my_agent.tools.adapters.browser_sessions import BrowserSessions  # noqa: E402
from my_agent.tools.adapters.cdp_browser import CdpChromiumBrowser, CdpClient  # noqa: E402
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction  # noqa: E402
from my_agent.tools.adapters.session_browser import SessionBrowser  # noqa: E402
from my_agent.tools.builtin.browser import BrowserRenderTool  # noqa: E402
from my_agent.tools.builtin.browser_handoff import BrowserHandoffTool  # noqa: E402
from my_agent.tools.builtin.browser_interact import BrowserInteractTool  # noqa: E402
from my_agent.tools.external_protocol import BrowserInteractionStep  # noqa: E402
from my_agent.tools.failures import PublicToolError  # noqa: E402
from my_agent.tools.protocol import ToolExecutionContext  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    visits = 0
    cookie_hits = 0

    def do_GET(self) -> None:
        if self.path == "/file":
            content = b"SHARED-BROWSER-DOWNLOAD"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="fixture.txt"')
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return
        type(self).visits += 1
        if "fixture=ok" in self.headers.get("Cookie", ""):
            type(self).cookie_hits += 1
        html = b"""<html><head><title>Session fixture</title></head><body>
        <p id="state" data-count="0" data-manual="pending">INITIAL</p>
        <button id="once" onclick="let s=document.querySelector('#state');
        s.dataset.count=String(Number(s.dataset.count)+1);s.textContent='CLICKED';
        sessionStorage.setItem('volatile','kept');localStorage.setItem('persistent','kept');
        document.cookie='fixture=ok; Max-Age=3600; Path=/';">Click once</button>
        <button id="manual" onclick="document.querySelector('#state').dataset.manual='done'">
        Manual confirmation</button><a id="download" href="/file">Download</a></body></html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        self.wfile.write(html)

    def log_message(self, format: str, *args: Any) -> None:
        pass


def executable() -> str:
    for path in [
        shutil.which("chrome"),
        shutil.which("msedge"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]:
        if path and Path(path).is_file():
            return path
    raise RuntimeError("Chrome or Edge is required")


async def verify(output: Path) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/app"
    browser, node = executable(), shutil.which("node")
    if node is None:
        raise RuntimeError("Node is required")
    context = ToolExecutionContext(run_id=uuid4(), conversation_id=uuid4(), workspace=output)
    worker = SandboxedChromiumInteraction(
        LocalProcessSandbox(output),
        browser,
        node,
        allowed_domains=("127.0.0.1",),
        allow_private_networks=True,
    )
    sessions = BrowserSessions(browser, allowed_domains=("127.0.0.1",), allow_private_networks=True)
    backend = SessionBrowser(sessions, worker)
    read, interact, handoff = (
        BrowserRenderTool(backend),
        BrowserInteractTool(backend),
        BrowserHandoffTool(backend),
    )
    results: dict[str, Any] = {"external_requests": 0, "llm_calls": 0}

    def save(name: str, payload: Any) -> None:
        (output / f"{name}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), "utf-8"
        )

    try:
        # Legacy entry points preserve the previous lifecycle: independent reader/action profiles.
        started = perf_counter()
        before = await worker.interact(
            url,
            [BrowserInteractionStep(action="click", selector="#once")],
            timeout_seconds=25,
            max_bytes=200_000,
            context=context,
        )
        before_read = await CdpChromiumBrowser(
            browser, allowed_domains=("127.0.0.1",), allow_private_networks=True
        ).render(url, timeout_seconds=15, context=context)
        save("before-action", before.model_dump(mode="json"))
        save("before-read", before_read.model_dump(mode="json"))
        assert 'data-count="1"' in before.html and 'data-count="0"' in before_read.html
        results["before_cross_tool_state_retained"] = False
        results["before_action_and_read_ms"] = round((perf_counter() - started) * 1000, 2)
        started = perf_counter()
        opened = await read.execute({"url": url}, context)
        page_id = opened["page_id"]
        save("after-open", opened)
        clicked = await interact.execute(
            {
                "page_id": page_id,
                "steps": [{"action": "click", "selector": "#once", "wait_ms": 100}],
            },
            context,
        )
        assert clicked["page_id"] == page_id and 'data-count="1"' in clicked["html"]
        followed = context.model_copy(update={"run_id": uuid4()})
        reread = await read.execute({"page_id": page_id}, followed)
        save("after-reread", reread)
        assert 'data-count="1"' in reread["html"]
        assert opened["status_code"] == 200 and reread["status_code"] is None
        results["after_cross_tool_and_followup_state_retained"] = True
        results["after_open_action_and_read_ms"] = round((perf_counter() - started) * 1000, 2)
        foreign = context.model_copy(update={"conversation_id": uuid4()})
        try:
            await read.execute({"page_id": page_id}, foreign)
            raise AssertionError("Foreign page accepted")
        except ValueError as error:
            assert "Unknown page_id" in str(error)
        results["conversation_isolation"] = True
        if os.name == "nt" or os.environ.get("DISPLAY"):
            control = await handoff.execute(
                {"page_id": page_id, "reason": "Local manual fixture"}, context
            )
            save("after-handoff", control)
            try:
                await read.execute({"page_id": page_id}, context)
                raise AssertionError("Agent accessed page during human control")
            except ValueError as error:
                assert "human control" in str(error)
            results["human_exclusive_control"] = True
            # Simulated user action on OUR LOCAL FIXTURE only, never website CAPTCHA automation.
            async with sessions.lease(context, page_id=page_id, human=True) as lease:
                async with connect(lease["page_endpoint"], max_size=None) as socket:
                    await CdpClient(socket).send(
                        "Runtime.evaluate",
                        {"expression": "document.querySelector('#manual').click()"},
                    )
            resumed = await handoff.resume_human({"page_id": page_id}, context)
            save("after-resume", resumed)
            assert 'data-count="1"' in resumed["html"] and 'data-manual="done"' in resumed["html"]
            results["resume_reads_without_replay"] = True
        else:
            try:
                await handoff.execute(
                    {"page_id": page_id, "reason": "Headless capability check"}, context
                )
            except PublicToolError as error:
                assert "visible desktop" in str(error)
            else:
                raise AssertionError("Headless human takeover was accepted")
            results["headless_handoff_rejected"] = True
            results["human_exclusive_control"] = None
            results["resume_reads_without_replay"] = None
            results["human_handoff_unavailable_reason"] = "No visible desktop"
        shot = await interact.execute(
            {
                "page_id": page_id,
                "steps": [{"action": "screenshot", "destination": "local-session.png"}],
            },
            context,
        )
        assert (output / "local-session.png").is_file()
        save("after-screenshot", shot)
        downloaded = await interact.execute(
            {
                "page_id": page_id,
                "steps": [
                    {"action": "download", "selector": "#download", "destination": "shared.txt"}
                ],
            },
            context,
        )
        assert (output / "shared.txt").read_bytes() == b"SHARED-BROWSER-DOWNLOAD"
        save("after-download", downloaded)
        results["shared_download"] = True
        try:
            await interact.execute(
                {"page_id": page_id, "steps": [{"action": "click", "selector": "#does-not-exist"}]},
                context,
            )
            raise AssertionError("Missing selector accepted")
        except PublicToolError as error:
            assert error.source_response is not None
            evidence = error.source_response.excerpt
            assert page_id in evidence and "#does-not-exist" in evidence
            assert "ws://127.0.0.1" not in evidence
            save("after-action-error", error.source_response.model_dump(mode="json"))
        reread = await read.execute({"page_id": page_id}, context)
        assert 'data-count="1"' in reread["html"]
        results["failure_keeps_page_and_original_diagnostics"] = True
        # Manager reconstruction is the same path used by a new CLI process.
        other_manager = BrowserSessions(
            browser, allowed_domains=("127.0.0.1",), allow_private_networks=True
        )
        async with other_manager.lease(context, page_id=page_id) as lease:
            async with connect(lease["page_endpoint"], max_size=None) as socket:
                storage = await CdpClient(socket).send(
                    "Runtime.evaluate",
                    {"expression": "sessionStorage.getItem('volatile')", "returnByValue": True},
                )
                assert storage["result"]["value"] == "kept"
        results["manager_reconstruction_retains_live_page"] = True
        # Persistent cookie and localStorage survive clean browser shutdown/restart.
        await sessions.close(context)
        await asyncio.sleep(1)
        reopened = await read.execute({"url": url}, context)
        async with sessions.lease(context, page_id=reopened["page_id"]) as lease:
            async with connect(lease["page_endpoint"], max_size=None) as socket:
                storage = await CdpClient(socket).send(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "({cookie:document.cookie,local:localStorage.getItem('persistent')})"
                        ),
                        "returnByValue": True,
                    },
                )
                assert storage["result"]["value"] == {"cookie": "fixture=ok", "local": "kept"}
        results["profile_restart_retains_cookie_and_local_storage"] = True
        try:
            await read.execute({"page_id": page_id}, context)
            raise AssertionError("Stale page accepted")
        except ValueError as error:
            assert "Unknown page_id" in str(error)
        results["stale_page_not_silently_reopened"] = True
        results["fixture_visits"] = Handler.visits
        results["fixture_cookie_hits"] = Handler.cookie_hits
        results["passed"] = True
        save("report", results)
        return results
    finally:
        await sessions.close(context)
        server.shutdown()
        server.server_close()
        thread.join(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "workspace/verification/browser-session-20261018/local",
    )
    arguments = parser.parse_args()
    print(json.dumps(asyncio.run(verify(arguments.output.resolve())), indent=2))
