"""Observe a human verification attempt in the Agent-owned browser, never solve it.

No CAPTCHA actions, fingerprint changes, cookies export, or model calls. A passive
pointer listener timestamps trusted human input; it does not inspect entered text.
Cross-origin iframe targets are observed through flattened CDP child sessions.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from websockets.asyncio.client import connect  # noqa: E402

from my_agent.tools.adapters.browser_sessions import BrowserSessions  # noqa: E402
from my_agent.tools.adapters.cdp_browser import CdpClient  # noqa: E402
from my_agent.tools.protocol import ToolExecutionContext  # noqa: E402

WORKSPACE = ROOT / "workspace/verification/browser-session-20261018/sciencedirect"
URL = "https://www.sciencedirect.com/browse/journals-and-books?contentType=RW"
SECRET_KEY = re.compile(
    r"^(cookie|cookieLine|set-cookie|authorization|proxy-authorization|x-api-key|"
    r"cf-turnstile-response|g-recaptcha-response|h-captcha-response|token|"
    r"access_token|refresh_token|password|secret|__cf_chl_tk|__cf_chl_rt_tk|"
    r"cf-chl-out|cf-chl-out-s)$",
    re.I,
)
POINTER_SCRIPT = """(() => {
  if (globalThis.__agentPassivePointerObserver) return;
  globalThis.__agentPassivePointerObserver = e => {
    if (e.isTrusted && typeof globalThis.agentDiagnosticPointer === 'function')
      globalThis.agentDiagnosticPointer(JSON.stringify({
      utc_ms: Date.now(), event_time_ms: e.timeStamp, isTrusted: e.isTrusted,
      pointerType: e.pointerType, tag: e.target?.tagName
    }));
  };
  document.addEventListener('pointerdown', globalThis.__agentPassivePointerObserver,
    {capture:true, passive:true});
})()"""
STATE_SCRIPT = """JSON.stringify({url:location.href,title:document.title,
 ready:document.readyState, text:document.body?.innerText || '',
 frames:[...document.querySelectorAll('iframe')].map(f=>({src:f.src,
 width:f.getBoundingClientRect().width,height:f.getBoundingClientRect().height})),
 utc_ms:Date.now()})"""
ENVIRONMENT_SCRIPT = """JSON.stringify({url:location.origin+location.pathname,
title:document.title,webdriver:navigator.webdriver,userAgent:navigator.userAgent,
uaData:navigator.userAgentData?.toJSON(),language:navigator.language,
languages:navigator.languages,platform:navigator.platform,cookieEnabled:navigator.cookieEnabled,
hardwareConcurrency:navigator.hardwareConcurrency,deviceMemory:navigator.deviceMemory,
maxTouchPoints:navigator.maxTouchPoints,timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,
viewport:{innerWidth,innerHeight,outerWidth,outerHeight,devicePixelRatio,
screenWidth:screen.width,screenHeight:screen.height,availWidth:screen.availWidth,
availHeight:screen.availHeight,colorDepth:screen.colorDepth},
documentState:{visibility:document.visibilityState,hidden:document.hidden,
focused:document.hasFocus(),secure:isSecureContext,crossOriginIsolated},
features:{cryptoSubtle:!!crypto.subtle,webAssembly:typeof WebAssembly,
webgl:typeof WebGLRenderingContext,webgl2:typeof WebGL2RenderingContext,indexedDB:typeof indexedDB},
navigation:performance.getEntriesByType('navigation').map(n=>({responseStatus:n.responseStatus,
nextHopProtocol:n.nextHopProtocol,type:n.type,transferSize:n.transferSize}))})"""


def utc() -> str:
    return datetime.now(UTC).isoformat()


def clean(value: Any, key: str = "") -> Any:
    if SECRET_KEY.fullmatch(key):
        return "[REDACTED credential]"
    if isinstance(value, dict):
        return {k: clean(v, k) for k, v in cast(dict[str, Any], value).items()}
    if isinstance(value, list):
        return [clean(v) for v in cast(list[Any], value)]
    if isinstance(value, str):
        # Do not expose credentials embedded in diagnostic URLs or form data.
        value = re.sub(
            r"(?i)((?:[?&]|^)(?:__cf_chl_tk|__cf_chl_rt_tk|cf-turnstile-response|"
            r"access_token|refresh_token|api_key|token)=)[^&\s\"<>]+",
            r"\1[REDACTED credential]",
            value,
        )
        return re.sub(
            r"(/cdn-cgi/challenge-platform/[^/\s]+/[^/\s]+/(?:fo|flow|i|pat|ci)/)"
            r"[^\s\"<>]+",
            r"\1[REDACTED verification path suffix]",
            value,
        )
    return value


class Capture:
    def __init__(self, socket: Any, output: Path, *, network_only: bool = False) -> None:
        self.socket, self.output = socket, output
        self.network_only = network_only
        self.counter = 0
        self.pending: dict[int, asyncio.Future[Any]] = {}
        self.tasks: set[asyncio.Task[Any]] = set()
        self.sessions: dict[str, Any] = {"": {"type": "page"}}
        self.requests: dict[tuple[str, str], dict[str, Any]] = {}
        self.response_count = 0
        self.clicks: list[dict[str, Any]] = []
        self.scripts: dict[str, str] = {}
        self.stream = (output / "events.jsonl").open("a", encoding="utf-8")

    def record(self, event: str, data: Any, session: str = "") -> None:
        self.stream.write(
            json.dumps(
                clean({"utc": utc(), "event": event, "session": session, "data": data}),
                ensure_ascii=False,
            )
            + "\n"
        )
        self.stream.flush()

    def launch(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def send(self, method: str, params: Any = None, session: str = "") -> Any:
        self.counter += 1
        ident = self.counter
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        payload: dict[str, Any] = {"id": ident, "method": method, "params": params or {}}
        if session:
            payload["sessionId"] = session
        try:
            await self.socket.send(json.dumps(payload))
            reply = await asyncio.wait_for(future, 12)
            if "error" in reply:
                raise RuntimeError(json.dumps(reply["error"]))
            return reply.get("result", {})
        finally:
            self.pending.pop(ident, None)

    async def configure(self, session: str = "") -> None:
        try:
            await self.send("Network.enable", {}, session)
            await self.send("Page.enable", {}, session)
            if self.network_only:
                self.record(
                    "observer.configured",
                    {
                        **self.sessions[session],
                        "mode": "network_only",
                        "console_observation": False,
                        "script_injection": False,
                        "child_target_autoattach": False,
                    },
                    session,
                )
                return
            await self.send("Runtime.enable", {}, session)
            await self.send("Runtime.addBinding", {"name": "agentDiagnosticPointer"}, session)
            script = await self.send(
                "Page.addScriptToEvaluateOnNewDocument", {"source": POINTER_SCRIPT}, session
            )
            self.scripts[session] = script["identifier"]
            await self.send("Runtime.evaluate", {"expression": POINTER_SCRIPT}, session)
            await self.send(
                "Target.setAutoAttach",
                {
                    "autoAttach": True,
                    "waitForDebuggerOnStart": False,
                    "flatten": True,
                },
                session,
            )
            self.record("observer.configured", self.sessions[session], session)
        except Exception as error:
            self.record("observer.configure_error", {"error": str(error)}, session)
            if not session:
                raise

    async def body(self, request: str, session: str) -> None:
        entry = self.requests.get((session, request), {})
        kind = entry.get("type")
        # Images/fonts/video are not relevant response text. No cookies are read.
        if kind not in {"Document", "XHR", "Fetch", "Ping", "Script"}:
            return
        try:
            result = await self.send("Network.getResponseBody", {"requestId": request}, session)
            body = result.get("body", "")
            if result.get("base64Encoded"):
                body = base64.b64decode(body).decode("utf-8", errors="replace")
            details: dict[str, Any] = {
                "request_id": request,
                "url": entry.get("url"),
                "chars": len(body),
                "type": kind,
            }
            # Challenge code/responses can carry live validation credentials.
            # Preserve protocol/status/timing/headers, not opaque challenge payloads.
            if "challenge-platform" in entry.get("url", "") or "turnstile" in entry.get("url", ""):
                details["body_omission"] = (
                    "Verification payload may contain live tokens; not persisted."
                )
            else:
                try:
                    details["body"] = clean(json.loads(body))
                except (ValueError, TypeError):
                    # Main challenge HTML contains embedded live token material, too.
                    if "Are you a robot?" in body or "_cf_chl_opt" in body:
                        details["body_omission"] = (
                            "Challenge HTML contains live tokens; visible text saved separately."
                        )
                    else:
                        details["body"] = clean(body)
            self.record("response.body", details, session)
        except Exception as error:
            self.record(
                "response.body_unavailable", {"request_id": request, "error": str(error)}, session
            )

    async def receive(self) -> None:
        async for raw in self.socket:
            message = json.loads(raw)
            if "id" in message:
                future = self.pending.get(message["id"])
                if future is not None and not future.done():
                    future.set_result(message)
                continue
            method = message.get("method", "")
            data = message.get("params", {})
            session = message.get("sessionId", "")
            if method == "Target.attachedToTarget":
                child = data["sessionId"]
                self.sessions[child] = data["targetInfo"]
                self.record(method, data, session)
                self.launch(self.configure(child))
            elif method == "Network.requestWillBeSent":
                request = dict(data["request"])
                entry = {"url": request.get("url", ""), "type": data.get("type")}
                self.requests[(session, data["requestId"])] = entry
                # Never persist opaque challenge POST payloads or auth form data.
                if "postData" in request:
                    request["postData"] = {
                        "omitted": "Potential credentials/verification tokens",
                        "chars": len(request["postData"]),
                    }
                request.pop("postDataEntries", None)
                self.record(method, {**data, "request": request}, session)
            elif method == "Network.responseReceived":
                self.response_count += 1
                self.record(method, data, session)
            elif method == "Network.loadingFinished":
                self.record(method, data, session)
                if not self.network_only:
                    self.launch(self.body(data["requestId"], session))
            elif method == "Runtime.bindingCalled" and data.get("name") == "agentDiagnosticPointer":
                click = {
                    "received_utc": utc(),
                    "session": session,
                    "pointer": json.loads(data["payload"]),
                }
                self.clicks.append(click)
                self.record("human.trusted_pointerdown", click, session)
                print(
                    json.dumps(
                        {
                            "event": "HUMAN_POINTER",
                            "utc": utc(),
                            "frame_type": self.sessions.get(session, {}).get("type"),
                        }
                    ),
                    flush=True,
                )
            elif method in {
                "Network.loadingFailed",
                "Network.requestWillBeSentExtraInfo",
                "Network.responseReceivedExtraInfo",
                "Page.frameNavigated",
                "Page.frameDetached",
                "Page.loadEventFired",
                "Runtime.consoleAPICalled",
                "Runtime.exceptionThrown",
                "Target.detachedFromTarget",
            }:
                # associatedCookies contains Cookie objects; keep blocked reasons only.
                if "associatedCookies" in data:
                    data = {
                        **data,
                        "associatedCookies": [
                            {
                                "blockedReasons": c.get("blockedReasons", []),
                                "cookie": "[REDACTED credential]",
                            }
                            for c in data["associatedCookies"]
                        ],
                    }
                if "blockedCookies" in data:
                    data = {
                        **data,
                        "blockedCookies": [
                            {
                                "blockedReasons": c.get("blockedReasons", []),
                                "cookieLine": "[REDACTED credential]",
                            }
                            for c in data["blockedCookies"]
                        ],
                    }
                # Raw response headersText would duplicate secret Set-Cookie values.
                data = {k: v for k, v in data.items() if k != "headersText"}
                self.record(method, data, session)

    async def snapshot(self, label: str) -> None:
        try:
            result = await self.send(
                "Runtime.evaluate",
                {
                    "expression": STATE_SCRIPT,
                    "returnByValue": True,
                },
            )
            state = json.loads(result["result"]["value"])
            (self.output / f"{label}.json").write_text(
                json.dumps(clean(state), ensure_ascii=False, indent=2), "utf-8"
            )
            self.record("page.snapshot", state)
            shot = await self.send("Page.captureScreenshot", {"format": "png"})
            (self.output / f"{label}.png").write_bytes(base64.b64decode(shot["data"]))
        except Exception as error:
            self.record("snapshot.failed", {"label": label, "error": str(error)})

    async def cleanup(self) -> None:
        for session, identifier in list(self.scripts.items()):
            try:
                await self.send(
                    "Page.removeScriptToEvaluateOnNewDocument", {"identifier": identifier}, session
                )
                await self.send(
                    "Runtime.evaluate",
                    {
                        "expression": """
                  document.removeEventListener('pointerdown',
                    globalThis.__agentPassivePointerObserver, true);
                  delete globalThis.__agentPassivePointerObserver;
                """
                    },
                    session,
                )
                await self.send(
                    "Runtime.removeBinding", {"name": "agentDiagnosticPointer"}, session
                )
            except Exception as error:
                self.record("observer.cleanup_unavailable", {"error": str(error)}, session)

    async def environment(self, label: str) -> dict[str, Any]:
        result = await self.send(
            "Runtime.evaluate",
            {
                "expression": ENVIRONMENT_SCRIPT,
                "returnByValue": True,
            },
        )
        value = json.loads(result["result"]["value"])
        (self.output / f"{label}-environment.json").write_text(
            json.dumps(clean(value), ensure_ascii=False, indent=2), "utf-8"
        )
        return value


async def main(*, new_window: bool = False, network_only: bool = False) -> None:
    output = WORKSPACE / ("manual-click-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    output.mkdir(parents=True)
    identities = json.loads((WORKSPACE / "context.json").read_text("utf-8"))
    context = ToolExecutionContext(
        workspace=WORKSPACE,
        run_id=UUID(identities["run_id"]),
        conversation_id=UUID(identities["conversation_id"]),
    )
    sessions = BrowserSessions(
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        allowed_domains=("*",),
        allow_private_networks=True,
    )
    try:
        async with sessions.lease(context, page_id=identities["page_id"], human=True) as lease:
            endpoint, page_id = lease["page_endpoint"], lease["page_id"]
    except Exception as error:
        # Lost page: release stale handoff and explicitly open a new page, same profile.
        await sessions.release_handoff(context, identities["page_id"])
        async with sessions.lease(context, url=URL) as lease:
            endpoint, page_id = lease["page_endpoint"], lease["page_id"]
        (output / "old-page-lost.json").write_text(json.dumps({"error": str(error)}), "utf-8")
        identities["page_id"] = page_id
        (WORKSPACE / "context.json").write_text(json.dumps(identities, indent=2), "utf-8")
    if new_window:
        # Explicit user-requested new window, same dedicated profile. Existing tabs stay intact.
        async with sessions.lease(context, page_id=page_id, human=True) as lease:
            async with connect(lease["endpoint"], max_size=None) as browser_socket:
                target = await CdpClient(browser_socket).send(
                    "Target.createTarget",
                    {
                        "url": "about:blank",
                        "newWindow": True,
                        "background": False,
                    },
                )
            page_id = str(uuid4())
            lease["state"].setdefault("pages", {})[page_id] = target["targetId"]
            # Register the diagnostic target atomically under the existing session lease lock.
            state_path = Path(lease["state_path"])
            temporary = state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(lease["state"]), "utf-8")
            temporary.replace(state_path)
        identities["page_id"] = page_id
        (WORKSPACE / "context.json").write_text(json.dumps(identities, indent=2), "utf-8")
        async with sessions.lease(context, page_id=page_id, human=True) as lease:
            endpoint = lease["page_endpoint"]
    (output / "context.json").write_text(json.dumps(identities, indent=2), "utf-8")
    (WORKSPACE / "active-manual-capture.json").write_text(
        json.dumps({"output": str(output), "page_id": page_id}, indent=2), "utf-8"
    )
    async with connect(endpoint, max_size=None) as socket:
        capture = Capture(socket, output, network_only=network_only)
        receiver = asyncio.create_task(capture.receive())
        try:
            await capture.configure()
            # Show the window before taking any screenshots; hidden windows can stall capture.
            await sessions.handoff(context, page_id)
            async with sessions.lease(context, page_id=page_id, human=True) as lease:
                async with connect(lease["endpoint"], max_size=None) as browser_socket:
                    client = CdpClient(browser_socket)
                    window = await client.send(
                        "Browser.getWindowForTarget", {"targetId": lease["target_id"]}
                    )
                    await client.send(
                        "Browser.setWindowBounds",
                        {
                            "windowId": window["windowId"],
                            "bounds": {"left": 60, "top": 60, "width": 1200, "height": 850},
                        },
                    )
                    confirmed = await client.send(
                        "Browser.getWindowBounds", {"windowId": window["windowId"]}
                    )
                    capture.record("browser.window_bounds", confirmed)
            await capture.send("Page.bringToFront")
            tree = await capture.send("Page.getFrameTree")
            if tree["frameTree"]["frame"].get("url") == "about:blank":
                await capture.send("Page.navigate", {"url": URL})
            else:
                await capture.send("Page.reload", {"ignoreCache": False})
            await asyncio.sleep(8)
            await capture.snapshot("before-click")
            environment = await capture.environment("before-click")
            await sessions.handoff(context, page_id)
            capture.record("capture.ready_for_user", {"page_id": page_id})
            print(
                json.dumps(
                    {
                        "event": "READY_FOR_MANUAL_CLICK",
                        "output": str(output),
                        "page_id": page_id,
                        "utc": utc(),
                        "mode": "network_only" if network_only else "full_diagnostic",
                        "webdriver": environment.get("webdriver"),
                        "title": environment.get("title"),
                        "observed_child_targets": len(capture.sessions) - 1,
                    }
                ),
                flush=True,
            )
            deadline = time.monotonic() + 1800
            ticks = 0
            while time.monotonic() < deadline and not (output / "stop.json").exists():
                await asyncio.sleep(2)
                ticks += 1
                if ticks % 3 == 0:
                    await capture.snapshot("latest")
                if receiver.done():
                    await receiver
                    break
            await capture.snapshot("after-click")
            await capture.environment("after-click")
            if capture.tasks:
                await asyncio.wait(capture.tasks, timeout=15)
            report = {
                "ended_utc": utc(),
                "page_id": page_id,
                "responses_observed": capture.response_count,
                "trusted_pointer_events": capture.clicks,
                "pointer_observation_enabled": not network_only,
                "mode": "network_only" if network_only else "full_diagnostic",
                "child_frame_network_coverage": not network_only,
                "sessions_observed": clean(capture.sessions),
                "stop_reason": "user_diagnostic_stop"
                if (output / "stop.json").exists()
                else "recording_deadline_or_browser_disconnect",
                "captcha_actions": 0,
                "llm_calls": 0,
                "credential_policy": (
                    "Auth/Cookie headers and verification payloads omitted; omissions explicit."
                ),
            }
            (output / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), "utf-8"
            )
            print(
                json.dumps({"event": "CAPTURE_FINISHED", "report": str(output / "report.json")}),
                flush=True,
            )
        finally:
            await capture.cleanup()
            for task in capture.tasks:
                task.cancel()
            receiver.cancel()
            with suppress(asyncio.CancelledError):
                await receiver
            capture.stream.close()


def redact_evidence(directory: Path) -> None:
    """Mechanical credential masking of this diagnostic's own generated artifacts."""
    directory = directory.resolve()
    if not directory.is_relative_to(WORKSPACE.resolve()):
        raise ValueError("Only this diagnostic workspace's evidence can be redacted.")
    changed: list[str] = []
    event_count = 0
    for path in sorted(directory.glob("*.json*")):
        if path.suffix not in {".json", ".jsonl"}:
            continue
        before = path.read_text("utf-8")
        if path.suffix == ".jsonl":
            records = [json.loads(line) for line in before.splitlines() if line]
            event_count += len(records)
            after = "".join(json.dumps(clean(row), ensure_ascii=False) + "\n" for row in records)
        else:
            after = json.dumps(clean(json.loads(before)), ensure_ascii=False, indent=2)
        if after != before:
            path.write_text(after, "utf-8")
            changed.append(path.name)
    print(
        json.dumps(
            {
                "redacted_directory": str(directory),
                "files_rewritten": changed,
                "events_preserved": event_count,
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--new-window", action="store_true")
    parser.add_argument(
        "--network-only",
        action="store_true",
        help="Network metadata only; no console observation or injected scripts",
    )
    parser.add_argument("--redact-existing", type=Path)
    arguments = parser.parse_args()
    if arguments.redact_existing:
        redact_evidence(arguments.redact_existing)
    else:
        asyncio.run(main(new_window=arguments.new_window, network_only=arguments.network_only))
