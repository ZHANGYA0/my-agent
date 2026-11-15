"""Local, conversation-owned Chromium sessions shared by reading and interaction.

Only opaque page IDs enter model output. DevTools endpoints and profile data stay local.
OS locks also serialize CLI processes; a crash releases the lock, not the browser profile.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from websockets.asyncio.client import connect

from my_agent.tools.adapters.cdp_browser import CdpClient
from my_agent.tools.failures import (
    PublicToolError,
    PublicToolValueError,
    ToolFailureCode,
    browser_error_evidence,
)
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext


def session_error(message: str) -> PublicToolValueError:
    # All callers use fixed developer-authored strings, never page text or credentials.
    error = PublicToolValueError(ToolFailureCode.BROWSER_ACTION_FAILED)
    error.args = (message,)
    error.source_response = browser_error_evidence({"phase": "browser_session", "message": message})
    return error


class BrowserBusyError(PublicToolError, TimeoutError):
    def __init__(self) -> None:
        super().__init__(ToolFailureCode.BROWSER_ACTION_FAILED)
        message = "Browser session is busy; retry after its current action."
        self.args = (message,)
        self.source_response = browser_error_evidence({"phase": "session_lock", "message": message})


@asynccontextmanager
async def session_lock(path: Path, timeout_seconds: float = 15) -> AsyncGenerator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        # Reading byte 0 before acquiring the Windows lock fails when another
        # process owns it. Inspect file size without touching the locked region.
        if os.fstat(stream.fileno()).st_size == 0:
            stream.write(b"0")
            stream.flush()
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if asyncio.get_running_loop().time() >= deadline:
                    raise BrowserBusyError() from None
                await asyncio.sleep(0.05)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class BrowserSessions:
    def __init__(
        self,
        executable: str,
        *,
        allowed_domains: tuple[str, ...],
        allow_private_networks: bool = False,
    ) -> None:
        self.executable = executable
        self.allowed_domains = allowed_domains
        self.allow_private_networks = allow_private_networks

    def directory(self, context: ToolExecutionContext) -> Path:
        root = context.workspace.resolve()
        directory = (
            root / ".my-agent" / "browser-sessions" / str(context.conversation_id or context.run_id)
        ).resolve()
        if not directory.is_relative_to(root):
            raise PermissionError("Browser session directory escapes workspace.")
        return directory

    async def validate_url(self, url: str) -> None:
        await validate_network_target(
            url,
            allowed_domains=self.allowed_domains,
            allow_private_networks=self.allow_private_networks,
        )

    @asynccontextmanager
    async def lease(
        self,
        context: ToolExecutionContext,
        *,
        url: str | None = None,
        page_id: str | None = None,
        human: bool = False,
    ) -> AsyncGenerator[dict[str, Any]]:
        directory = self.directory(context)
        async with session_lock(directory / "session.lock"):
            state_path = directory / "session.json"
            state: dict[str, Any] = (
                json.loads(state_path.read_text("utf-8")) if state_path.is_file() else {}
            )
            if page_id and page_id not in state.get("pages", {}):
                raise session_error("Unknown page_id for this conversation; open a URL first.")
            if state.get("human_page") and not human:
                raise session_error(
                    "Browser is under human control. Continue or cancel handoff first."
                )
            if url:
                await self.validate_url(url)
            policy = {"domains": list(self.allowed_domains), "private": self.allow_private_networks}
            if state and state.get("policy") != policy:
                raise session_error(
                    "Browser network policy changed; close this session before reuse."
                )
            targets = await self._targets(state)
            if targets is None:
                if page_id:
                    raise session_error(
                        "Browser/page was lost. Open the URL again; actions were not replayed."
                    )
                try:
                    state = await self._start(directory, policy)
                except Exception as cause:
                    error = PublicToolError(ToolFailureCode.BROWSER_ACTION_FAILED)
                    log = directory / "browser.stderr.log"
                    error.source_response = browser_error_evidence(
                        {
                            "phase": "browser_launch",
                            "exception_type": type(cause).__name__,
                            "message": str(cause),
                            "stderr": log.read_text("utf-8", errors="replace")
                            if log.is_file()
                            else "",
                        }
                    )
                    raise error from cause
                self._save(state_path, state)
                targets = await self._targets(state)
            assert targets is not None
            if page_id:
                target_id = state["pages"][page_id]
            else:
                async with connect(state["endpoint"], max_size=None) as socket:
                    result = await CdpClient(socket).send(
                        "Target.createTarget", {"url": "about:blank"}
                    )
                target_id = result["targetId"]
                page_id = str(uuid4())
                state.setdefault("pages", {})[page_id] = target_id
                self._save(state_path, state)
                targets = await self._targets(state)
            target = next((item for item in targets or [] if item["id"] == target_id), None)
            if target is None:
                raise session_error(
                    "Page was closed; open its URL again. No actions were replayed."
                )
            current_url = target.get("url", "about:blank")
            if current_url != "about:blank":
                await self.validate_url(current_url)
            yield {
                "state": state,
                "state_path": state_path,
                "page_id": page_id,
                "target_id": target_id,
                "port": state["port"],
                "endpoint": state["endpoint"],
                "page_endpoint": target["webSocketDebuggerUrl"],
            }

    @staticmethod
    def _save(path: Path, state: dict[str, Any]) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        temporary.replace(path)

    @staticmethod
    async def _targets(state: dict[str, Any]) -> list[dict[str, Any]] | None:
        if not state:
            return None
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=2) as client:
                base = f"http://127.0.0.1:{int(state['port'])}"
                version = (await client.get(base + "/json/version")).json()
                if version.get("webSocketDebuggerUrl") != state["endpoint"]:
                    return None
                return (await client.get(base + "/json/list")).json()
        except (httpx.HTTPError, ValueError, KeyError):
            return None

    async def _start(self, directory: Path, policy: dict[str, Any]) -> dict[str, Any]:
        profile = (directory / "profile").resolve()
        if not profile.is_relative_to(directory):
            raise PermissionError("Browser profile escapes its session directory.")
        profile.mkdir(parents=True, exist_ok=True)
        discovery = profile / "DevToolsActivePort"
        discovery.unlink(missing_ok=True)
        rule = (
            "EXCLUDE *"
            if "*" in self.allowed_domains
            else "MAP * ~NOTFOUND"
            + "".join(f", EXCLUDE {domain}" for domain in self.allowed_domains)
        )
        args = [
            self.executable,
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--autoplay-policy=no-user-gesture-required",
            "--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=0",
            f"--user-data-dir={profile}",
            f"--host-resolver-rules={rule}",
            "--start-minimized",
            "about:blank",
        ]
        if os.name != "nt" and not os.environ.get("DISPLAY"):
            args.insert(1, "--headless=new")
        with (directory / "browser.stderr.log").open("ab") as stderr:
            process = await asyncio.to_thread(
                subprocess.Popen,
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
                creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
                start_new_session=os.name != "nt",
            )
        try:
            for _ in range(150):
                if process.poll() is not None:
                    raise RuntimeError(f"Browser exited during launch: {process.returncode}.")
                if discovery.is_file():
                    lines = discovery.read_text("utf-8").splitlines()
                    if len(lines) >= 2:
                        return {
                            "port": int(lines[0]),
                            "endpoint": f"ws://127.0.0.1:{int(lines[0])}{lines[1]}",
                            "pages": {},
                            "human_page": None,
                            "policy": policy,
                        }
                await asyncio.sleep(0.1)
            raise TimeoutError("Browser launch timed out; inspect browser.stderr.log.")
        except BaseException:
            process.terminate()
            await asyncio.to_thread(process.wait, 5)
            raise

    async def handoff(self, context: ToolExecutionContext, page_id: str) -> dict[str, Any]:
        if os.name != "nt" and not os.environ.get("DISPLAY"):
            raise session_error("Human takeover needs a visible desktop; this browser is headless.")
        async with self.lease(context, page_id=page_id, human=True) as lease:
            async with connect(lease["endpoint"], max_size=None) as socket:
                client = CdpClient(socket)
                window = await client.send(
                    "Browser.getWindowForTarget", {"targetId": lease["target_id"]}
                )
                await client.send(
                    "Browser.setWindowBounds",
                    {"windowId": window["windowId"], "bounds": {"windowState": "normal"}},
                )
            async with connect(lease["page_endpoint"], max_size=None) as socket:
                await CdpClient(socket).send("Page.bringToFront")
            lease["state"]["human_page"] = page_id
            self._save(lease["state_path"], lease["state"])
            return {
                "page_id": page_id,
                "status": "waiting_for_user",
                "guidance": "Complete login or verification in the browser, then continue. "
                "The agent will reread the current page, not replay prior actions.",
            }

    async def release_handoff(self, context: ToolExecutionContext, page_id: str) -> None:
        # Release control even if Chrome/the tab disappeared. The following read
        # reports that loss; the agent must then be able to open a URL again.
        directory = self.directory(context)
        async with session_lock(directory / "session.lock"):
            path = directory / "session.json"
            if not path.is_file():
                raise session_error("Browser session was lost; open the URL again.")
            state: dict[str, Any] = json.loads(path.read_text("utf-8"))
            if page_id not in state.get("pages", {}):
                raise session_error("Unknown page_id for this conversation; open a URL first.")
            if state.get("human_page") not in {None, page_id}:
                raise session_error("This page is not waiting for human input.")
            # Idempotent read-only continuation permits recovery after a crash between
            # release and recording. Runtime rejects concurrent durable continuations.
            state["human_page"] = None
            self._save(path, state)

    async def close(self, context: ToolExecutionContext) -> None:
        directory = self.directory(context)
        async with session_lock(directory / "session.lock"):
            path = directory / "session.json"
            if not path.is_file():
                return
            state = json.loads(path.read_text("utf-8"))
            if await self._targets(state) is not None:
                async with connect(state["endpoint"], max_size=None) as socket:
                    await CdpClient(socket).send("Browser.close")
            path.unlink(missing_ok=True)
