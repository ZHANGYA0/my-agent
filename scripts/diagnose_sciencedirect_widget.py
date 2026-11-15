"""One normal navigation in the existing Agent profile, with read-only load diagnostics.

Does not click, fill, solve, or modify any verification widget; no cookie/header export.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from websockets.asyncio.client import connect  # noqa: E402

from my_agent.sandbox.local import LocalProcessSandbox  # noqa: E402
from my_agent.tools.adapters.browser_sessions import BrowserSessions  # noqa: E402
from my_agent.tools.adapters.cdp_browser import CdpClient  # noqa: E402
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction  # noqa: E402
from my_agent.tools.adapters.session_browser import SessionBrowser  # noqa: E402
from my_agent.tools.builtin.browser import BrowserRenderTool  # noqa: E402
from my_agent.tools.builtin.browser_handoff import BrowserHandoffTool  # noqa: E402
from my_agent.tools.builtin.browser_interact import BrowserInteractTool  # noqa: E402
from my_agent.tools.failures import browser_error_evidence  # noqa: E402
from my_agent.tools.protocol import ToolExecutionContext  # noqa: E402

URL = "https://www.sciencedirect.com/browse/journals-and-books?contentType=RW"
WORKSPACE = ROOT / "workspace/verification/browser-session-20261018/sciencedirect"


async def main() -> dict[str, Any]:
    output = WORKSPACE / ("retry-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    output.mkdir()

    def save(name: str, data: Any) -> None:
        (output / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")

    identities = json.loads((WORKSPACE / "context.json").read_text("utf-8"))
    save("context-before.json", identities)
    context = ToolExecutionContext(
        workspace=WORKSPACE,
        run_id=UUID(identities["run_id"]),
        conversation_id=UUID(identities["conversation_id"]),
    )
    chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    node = shutil.which("node")
    assert node is not None
    sessions = BrowserSessions(chrome, allowed_domains=("*",), allow_private_networks=True)
    backend = SessionBrowser(
        sessions,
        SandboxedChromiumInteraction(
            LocalProcessSandbox(WORKSPACE),
            chrome,
            node,
            allowed_domains=("*",),
            allow_private_networks=True,
        ),
    )
    reader, actor = BrowserRenderTool(backend), BrowserInteractTool(backend)
    # A new page in the SAME profile. Do not pretend that the lost old page survived.
    async with sessions.lease(context, url=URL) as lease:
        page_id, endpoint = lease["page_id"], lease["page_endpoint"]
    identities["page_id"] = page_id
    (WORKSPACE / "context.json").write_text(json.dumps(identities, indent=2), "utf-8")
    events: list[dict[str, Any]] = []
    requests: dict[str, str] = {}
    async with connect(endpoint, max_size=None) as socket:
        client = CdpClient(socket)
        await client.send("Network.enable")
        await client.send("Runtime.enable")
        tree = await client.send("Page.getFrameTree")
        main_frame = tree["frameTree"]["frame"]["id"]

        async def observe() -> None:
            async for raw in socket:
                event = json.loads(raw)
                method, data = event.get("method"), event.get("params", {})
                if method == "Network.requestWillBeSent":
                    requests[data["requestId"]] = data["request"]["url"]
                elif method == "Network.responseReceived":
                    response = data["response"]
                    events.append(
                        {
                            "event": method,
                            "url": response["url"],
                            "status": response["status"],
                            "type": data.get("type"),
                            "main_document": data.get("frameId") == main_frame
                            and data.get("type") == "Document",
                            "mime_type": response.get("mimeType"),
                            "protocol": response.get("protocol"),
                        }
                    )
                elif method == "Network.loadingFailed":
                    events.append(
                        {
                            "event": method,
                            "url": requests.get(data.get("requestId", "")),
                            "details": data,
                        }
                    )
                elif method in {"Runtime.consoleAPICalled", "Runtime.exceptionThrown"}:
                    events.append({"event": method, "details": data})

        observer = asyncio.create_task(observe())
        try:
            initial = await backend.interact(
                URL,
                [],
                page_id=page_id,
                timeout_seconds=45,
                max_bytes=64 * 1024 * 1024,
                context=context,
            )
            save("initial-page.json", initial.model_dump(mode="json"))
            await asyncio.sleep(10)
            final = await reader.execute({"page_id": page_id}, context)
            save("final-page.json", final)
            (output / "final.html").write_text(final["html"], "utf-8")
            destination = (output / "final.png").relative_to(WORKSPACE).as_posix()
            await actor.execute(
                {
                    "page_id": page_id,
                    "steps": [{"action": "screenshot", "destination": destination}],
                },
                context,
            )
        finally:
            observer.cancel()
            with suppress(asyncio.CancelledError):
                await observer
    # Apply existing credential filtering; do not capture request/response headers or cookies.
    evidence = browser_error_evidence({"events": events})
    save("load-diagnostics.json", json.loads(evidence.excerpt))
    report: dict[str, Any] = {
        "time_utc": datetime.now(UTC).isoformat(),
        "url": final["url"],
        "title": final.get("title"),
        "page_id": page_id,
        "initial_http_status": initial.status_code,
        "main_document_responses": [event for event in events if event.get("main_document")],
        "failed_loads": [event for event in events if event["event"] == "Network.loadingFailed"],
        "http_errors": [event for event in events if event.get("status", 0) >= 400],
        "console_event_count": sum(event["event"].startswith("Runtime.") for event in events),
        "html_chars": len(final["html"]),
        "screenshot": str(output / "final.png"),
        "captcha_actions": 0,
        "model_calls": 0,
        "profile": "same Agent profile; new page",
    }
    if "Are you a robot?" in final["html"] or "CPE00001" in final["html"]:
        report["handoff"] = await BrowserHandoffTool(backend).execute(
            {"page_id": page_id, "reason": "Retry access verification; no CAPTCHA automation"},
            context,
        )
    save("report.json", report)
    print(
        json.dumps(
            {
                "report": str(output / "report.json"),
                "title": report["title"],
                "initial_http_status": initial.status_code,
                "failed_loads": len(report["failed_loads"]),
                "http_errors": len(report["http_errors"]),
                "screenshot": report["screenshot"],
            },
            ensure_ascii=True,
        ),
        flush=True,
    )
    return report


if __name__ == "__main__":
    asyncio.run(main())
