"""用受限的宿主 Chromium 会话渲染需要 JavaScript 的公开网页。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast

import httpx
from websockets.asyncio.client import connect

from my_agent.tools.external_protocol import BrowserPage
from my_agent.tools.failures import PublicToolError, ToolFailureCode, browser_error_evidence
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext


def _browser_failure(diagnostics: dict[str, object]) -> PublicToolError:
    error = PublicToolError(ToolFailureCode.BROWSER_ACTION_FAILED)
    error.source_response = browser_error_evidence(diagnostics)
    return error


class _CdpClient:
    def __init__(self, websocket: Any) -> None:
        self._websocket = websocket
        self._next_id = 1

    async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        await self._websocket.send(
            json.dumps({"id": request_id, "method": method, "params": params or {}})
        )
        while True:
            raw = await self._websocket.recv()
            try:
                message: object = json.loads(str(raw))
            except ValueError as cause:
                raise _browser_failure(
                    {"phase": "cdp_decode", "raw_response": str(raw), "message": str(cause)}
                ) from cause
            if not isinstance(message, dict):
                continue
            typed_message = cast(dict[str, object], message)
            if typed_message.get("id") != request_id:
                continue
            error = typed_message.get("error")
            if error is not None:
                raise _browser_failure(
                    {"phase": "cdp_command", "method": method, "protocol_error": error}
                )
            result = typed_message.get("result", {})
            return cast(dict[str, Any], result) if isinstance(result, dict) else {}


# Shared public connection helper; retain the private name for existing adapters/tests.
CdpClient = _CdpClient


class CdpChromiumBrowser:
    """在临时 Profile 中启动普通 Chromium, 并在页面稳定后读取 DOM。

    浏览器进程与通用命令 Sandbox 分离。初始 URL 仍经过私网和域名策略校验, Chrome 的
    host-resolver 规则继续阻止未授权域名; 因此启用 WSL/容器命令隔离时无需牺牲浏览器能力。
    """

    def __init__(
        self,
        executable: str,
        *,
        allow_private_networks: bool = False,
        allowed_domains: tuple[str, ...] = (),
        minimum_settle_seconds: float = 5.0,
        max_html_bytes: int = 64 * 1024 * 1024,
    ) -> None:
        self._executable = executable
        self._allow_private_networks = allow_private_networks
        self._allowed_domains = allowed_domains
        self._minimum_settle_seconds = minimum_settle_seconds
        self._max_html_bytes = max_html_bytes

    async def render(
        self,
        url: str,
        *,
        timeout_seconds: float,
        context: ToolExecutionContext,
    ) -> BrowserPage:
        await validate_network_target(
            url,
            allow_private_networks=self._allow_private_networks,
            allowed_domains=self._allowed_domains,
        )
        profile = (context.workspace / ".my-agent" / "browser" / str(context.run_id)).resolve()
        workspace = context.workspace.resolve()
        if not profile.is_relative_to(workspace):
            raise PermissionError("Browser profile escapes workspace.")
        profile.mkdir(parents=True, exist_ok=True)

        try:
            process = await self._start_browser(profile)
        except Exception as cause:
            raise _browser_failure(
                {
                    "phase": "browser_launch",
                    "exception_type": type(cause).__name__,
                    "message": str(cause),
                }
            ) from cause
        stderr_chunks: list[bytes] = []

        async def drain_stderr() -> None:
            if process.stderr is not None:
                while chunk := await process.stderr.read(65_536):
                    stderr_chunks.append(chunk)

        stderr_task = asyncio.create_task(drain_stderr())
        browser_client: _CdpClient | None = None
        phase = "debug_endpoint"
        failure: Exception | None = None
        rendered: BrowserPage | None = None
        try:
            port, browser_path = await self._wait_for_debug_endpoint(
                profile, process, timeout_seconds=min(timeout_seconds, 15)
            )
            browser_url = f"ws://127.0.0.1:{port}{browser_path}"
            phase = "browser_connect"
            async with connect(browser_url, max_size=None, open_timeout=5) as browser_socket:
                browser_client = _CdpClient(browser_socket)
                page_url = await self._page_websocket_url(port)
                async with connect(page_url, max_size=None, open_timeout=5) as page_socket:
                    page = _CdpClient(page_socket)
                    await page.send("Page.enable")
                    await page.send("Runtime.enable")
                    phase = "navigation"
                    navigation = await page.send("Page.navigate", {"url": url})
                    if navigation.get("errorText"):
                        raise _browser_failure({"phase": phase, "navigation_result": navigation})
                    phase = "page_settle"
                    snapshot = await self._wait_until_settled(page, timeout_seconds)
                    phase = "final_snapshot"
                    final = await self._evaluate(
                        page,
                        "({url:location.href,title:document.title,html:"
                        "document.documentElement?document.documentElement.outerHTML:''})",
                    )
                    final_url = str(final.get("url") or snapshot.get("url") or url)
                    html = str(final.get("html") or "")
                    encoded = html.encode("utf-8")
                    truncated = len(encoded) > self._max_html_bytes
                    if truncated:
                        raise PublicToolError(ToolFailureCode.SOURCE_RESPONSE_TRUNCATED)
                    rendered = BrowserPage(
                        url=final_url,
                        html=html,
                        stderr="",
                        truncated=truncated,
                    )
        except Exception as cause:
            failure = cause
        finally:
            if browser_client is not None:
                try:
                    await browser_client.send("Browser.close")
                except Exception:
                    pass
            await self._stop_browser(process)
            await stderr_task
        stderr = b"".join(stderr_chunks).decode("utf-8", errors="replace")
        if failure is not None:
            diagnostics: dict[str, object] = {
                "phase": phase,
                "exception_type": type(failure).__name__,
                "message": str(failure),
                "stderr": stderr,
                "exit_code": process.returncode,
            }
            if (
                isinstance(failure, PublicToolError)
                and failure.code == ToolFailureCode.SOURCE_RESPONSE_TRUNCATED
            ):
                failure.source_response = browser_error_evidence(diagnostics, truncated=True)
                raise failure
            if isinstance(failure, PublicToolError) and failure.source_response is not None:
                diagnostics["cause"] = json.loads(failure.source_response.excerpt)
            raise _browser_failure(diagnostics) from failure
        assert rendered is not None
        return rendered.model_copy(update={"stderr": stderr})

    async def _start_browser(self, profile: Path) -> asyncio.subprocess.Process:
        # Chromium leaves this discovery file behind after Browser.close().  Reusing the
        # same run profile without removing it can make the next call connect to the old,
        # already-closed debugging port before the new process writes its endpoint.
        try:
            (profile / "DevToolsActivePort").unlink()
        except FileNotFoundError:
            pass
        arguments = [
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--metrics-recording-only",
            "--remote-debugging-port=0",
            "--start-minimized",
            "--window-position=-32000,-32000",
            "--window-size=1280,900",
            self._host_resolver_rule(),
            f"--user-data-dir={profile}",
            "about:blank",
        ]
        if os.name != "nt" and not os.environ.get("DISPLAY"):
            arguments.insert(0, "--headless=new")
        creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0
        return await asyncio.create_subprocess_exec(
            self._executable,
            *arguments,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            creationflags=creationflags,
        )

    async def _wait_for_debug_endpoint(
        self,
        profile: Path,
        process: asyncio.subprocess.Process,
        *,
        timeout_seconds: float,
    ) -> tuple[int, str]:
        endpoint = profile / "DevToolsActivePort"
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while asyncio.get_running_loop().time() < deadline:
            if process.returncode is not None:
                raise RuntimeError(f"Chromium exited before rendering (code {process.returncode}).")
            try:
                text = await asyncio.to_thread(endpoint.read_text, encoding="utf-8")
            except (FileNotFoundError, PermissionError, OSError):
                await asyncio.sleep(0.1)
                continue
            lines = text.splitlines()
            if len(lines) >= 2:
                return int(lines[0]), lines[1]
            await asyncio.sleep(0.1)
        raise TimeoutError("Chromium DevTools endpoint was not created in time.")

    @staticmethod
    async def _page_websocket_url(port: int) -> str:
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            response = await client.get(f"http://127.0.0.1:{port}/json/list")
            response.raise_for_status()
            targets: object = response.json()
        if isinstance(targets, list):
            for target in cast(list[object], targets):
                if not isinstance(target, dict):
                    continue
                typed_target = cast(dict[str, object], target)
                if typed_target.get("type") == "page":
                    websocket_url = typed_target.get("webSocketDebuggerUrl")
                    if isinstance(websocket_url, str):
                        return websocket_url
        raise RuntimeError("Chromium page target was not found.")

    async def _wait_until_settled(self, page: _CdpClient, timeout_seconds: float) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + timeout_seconds
        previous: tuple[str, str, int] | None = None
        stable_count = 0
        last_snapshot: dict[str, Any] = {}
        evaluation_failures: list[object] = []
        while loop.time() < deadline:
            try:
                snapshot = await self._evaluate(
                    page,
                    "({url:location.href,title:document.title,ready:document.readyState,"
                    "length:document.documentElement?document.documentElement.outerHTML.length:0,"
                    "securityInterstitial:!!document.getElementById('anubis_challenge')})",
                )
            except RuntimeError as error:
                evaluation_failures.append(
                    json.loads(error.source_response.excerpt)
                    if isinstance(error, PublicToolError) and error.source_response
                    else {"exception_type": type(error).__name__, "message": str(error)}
                )
                await asyncio.sleep(0.25)
                continue
            last_snapshot = snapshot
            signature = (
                str(snapshot.get("url") or ""),
                str(snapshot.get("title") or ""),
                int(snapshot.get("length") or 0),
            )
            stable_count = stable_count + 1 if signature == previous else 0
            previous = signature
            minimum_elapsed = loop.time() - started >= self._minimum_settle_seconds
            if (
                minimum_elapsed
                and snapshot.get("ready") == "complete"
                and not snapshot.get("securityInterstitial")
                and stable_count >= 2
            ):
                return snapshot
            await asyncio.sleep(0.25)
        if last_snapshot:
            return last_snapshot
        raise _browser_failure(
            {
                "phase": "page_settle",
                "timed_out": True,
                "timeout_seconds": timeout_seconds,
                "message": "Browser page did not become readable before the timeout.",
                "evaluation_failures": evaluation_failures,
            }
        )

    @staticmethod
    async def _evaluate(page: _CdpClient, expression: str) -> dict[str, Any]:
        result = await page.send(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
        )
        if result.get("exceptionDetails"):
            raise _browser_failure(
                {"phase": "page_evaluate", "exception_details": result["exceptionDetails"]}
            )
        remote = result.get("result")
        typed_remote = cast(dict[str, object], remote) if isinstance(remote, dict) else {}
        value = typed_remote.get("value")
        return cast(dict[str, Any], value) if isinstance(value, dict) else {}

    @staticmethod
    async def _stop_browser(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            await asyncio.wait_for(process.wait(), timeout=3)
        except TimeoutError:
            process.kill()
            await process.wait()

    def _host_resolver_rule(self) -> str:
        if "*" in self._allowed_domains:
            return "--host-resolver-rules=EXCLUDE *"
        exclusions = ", ".join(
            f"EXCLUDE {domain}" for domain in self._allowed_domains if domain != "*"
        )
        rule = "MAP * ~NOTFOUND"
        if exclusions:
            rule = f"{rule}, {exclusions}"
        return f"--host-resolver-rules={rule}"
