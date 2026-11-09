# ruff: noqa: ASYNC240
"""ScienceDirect access-only validation using the shared production browser backend.

No LLM, Exa, cookies export, CAPTCHA automation, or historical-answer evaluation.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from my_agent.sandbox.local import LocalProcessSandbox  # noqa: E402
from my_agent.tools.adapters.browser_sessions import BrowserSessions  # noqa: E402
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction  # noqa: E402
from my_agent.tools.adapters.httpx_web import HttpxWebClient  # noqa: E402
from my_agent.tools.adapters.session_browser import SessionBrowser  # noqa: E402
from my_agent.tools.builtin.browser import BrowserRenderTool  # noqa: E402
from my_agent.tools.builtin.browser_handoff import BrowserHandoffTool  # noqa: E402
from my_agent.tools.builtin.browser_interact import BrowserInteractTool  # noqa: E402
from my_agent.tools.protocol import ToolExecutionContext  # noqa: E402

URL = "https://www.sciencedirect.com/browse/journals-and-books?contentType=RW"


def save(directory: Path, name: str, value: Any) -> None:
    (directory / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


async def run(output: Path, action: str, browser: str) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("Node is required")
    context_path = output / "context.json"
    if action == "probe":
        if context_path.exists():
            raise ValueError(
                "Existing probe found; use continue/close or a fresh output directory."
            )
        identities = {"run_id": str(uuid4()), "conversation_id": str(uuid4())}
    else:
        identities = json.loads(context_path.read_text("utf-8"))
    context = ToolExecutionContext(
        workspace=output,
        run_id=UUID(identities["run_id"]),
        conversation_id=UUID(identities["conversation_id"]),
    )
    if action == "probe":
        save(output, "context.json", identities)
    sessions = BrowserSessions(browser, allowed_domains=("*",), allow_private_networks=True)
    backend = SessionBrowser(
        sessions,
        SandboxedChromiumInteraction(
            LocalProcessSandbox(output),
            browser,
            node,
            allowed_domains=("*",),
            allow_private_networks=True,
        ),
    )
    reader, actor, handoff = (
        BrowserRenderTool(backend),
        BrowserInteractTool(backend),
        BrowserHandoffTool(backend),
    )
    if action == "close":
        await sessions.close(context)
        return {"status": "closed", "profile_preserved": True}
    if action == "probe":
        direct = await HttpxWebClient(allowed_domains=("*",), allow_private_networks=True).fetch(
            URL, timeout_seconds=30, max_bytes=64 * 1024 * 1024
        )
        save(output, "before-http.json", direct.model_dump(mode="json"))
        result = await reader.execute({"url": URL, "timeout_seconds": 60}, context)
        identities["page_id"] = str(result["page_id"])
        save(output, "context.json", identities)
    else:
        result = await handoff.resume_human({"page_id": identities["page_id"]}, context)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    label = f"{action}-{timestamp}"
    save(output, f"{label}-browser.json", result)
    html = str(result["html"])
    (output / f"{label}.html").write_text(html, encoding="utf-8")
    shot_name = f"{label}.png"
    await actor.execute(
        {
            "page_id": identities["page_id"],
            "steps": [{"action": "screenshot", "destination": shot_name}],
        },
        context,
    )
    report = {
        "action": action,
        "time_utc": datetime.now(UTC).isoformat(),
        "url": result["url"],
        "title": result.get("title"),
        "status_code": result.get("status_code"),
        "page_id": identities["page_id"],
        "html_chars": len(html),
        "screenshot": str(output / shot_name),
        "llm_calls": 0,
        "exa_calls": 0,
        "observed_markers": [
            value
            for value in (
                "Are you a robot?",
                "CPE00001",
                "Showing 333",
                "Browse journals and books",
            )
            if value.casefold() in html.casefold()
        ],
        "interpretation": "Markers are observations only; inspect screenshot and actual page.",
    }
    # Always hand over the SAME page if the diagnostic observes an access challenge.
    # This branch belongs to the verifier, not a site-specific production rule.
    if "Are you a robot?" in html or "CPE00001" in html:
        report["handoff"] = await handoff.execute(
            {"page_id": identities["page_id"], "reason": "ScienceDirect access verification"},
            context,
        )
    save(output, f"{label}-report.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--action", choices=["probe", "continue", "close"], default="probe")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "workspace/verification/browser-session-20261018/sciencedirect",
    )
    parser.add_argument(
        "--browser", default=r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    )
    args = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(run(args.output.resolve(), args.action, args.browser)),
            ensure_ascii=False,
            indent=2,
        )
    )
