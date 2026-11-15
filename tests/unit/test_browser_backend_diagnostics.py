"""All browser backends retain errors as data, separate from trusted guidance."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.adapters.cdp_browser import CdpChromiumBrowser, _CdpClient
from my_agent.tools.adapters.sandbox_browser import SandboxedChromiumBrowser
from my_agent.tools.failures import PublicToolError
from my_agent.tools.protocol import ToolExecutionContext


@pytest.mark.asyncio
async def test_cdp_protocol_error_retains_unknown_nested_fields() -> None:
    original = {
        "code": -32000,
        "message": "Target closed; diagnostic-id=42",
        "data": {"new_field": ["exact", "unmodified"]},
    }

    class Socket:
        async def send(self, message: str) -> None:
            assert json.loads(message)["method"] == "Page.navigate"

        async def recv(self) -> str:
            return json.dumps({"id": 1, "error": original})

    with pytest.raises(PublicToolError) as caught:
        await _CdpClient(Socket()).send("Page.navigate")
    assert caught.value.source_response
    assert json.loads(caught.value.source_response.excerpt)["protocol_error"] == original
    assert "diagnostic-id" not in caught.value.public_summary


@pytest.mark.asyncio
async def test_cdp_page_exception_retains_original_details() -> None:
    details = {
        "text": "Uncaught",
        "exception": {"description": "TypeError: unexpected page"},
        "lineNumber": 42,
        "unknown": {"keep": True},
    }

    class Socket:
        async def send(self, message: str) -> None:
            pass

        async def recv(self) -> str:
            return json.dumps({"id": 1, "result": {"exceptionDetails": details}})

    with pytest.raises(PublicToolError) as caught:
        await CdpChromiumBrowser._evaluate(_CdpClient(Socket()), "document.title")
    assert caught.value.source_response
    assert json.loads(caught.value.source_response.excerpt)["exception_details"] == details


@pytest.mark.asyncio
async def test_cdp_malformed_response_retains_received_text() -> None:
    class Socket:
        async def send(self, message: str) -> None:
            pass

        async def recv(self) -> str:
            return "not-json; important-original-diagnostic"

    with pytest.raises(PublicToolError) as caught:
        await _CdpClient(Socket()).send("Page.navigate")
    assert caught.value.source_response
    data = json.loads(caught.value.source_response.excerpt)
    assert data["raw_response"] == "not-json; important-original-diagnostic"


@pytest.mark.asyncio
@pytest.mark.parametrize("timed_out", [False, True])
async def test_sandbox_render_failure_retains_stdout_stderr_and_exit(
    tmp_path: Path,
    timed_out: bool,
) -> None:
    class Sandbox:
        def workspace_path(self, path: Path) -> str:
            return str(path)

        async def execute(self, request: CommandRequest) -> CommandResult:
            return CommandResult(
                exit_code=17,
                stdout="partial DOM\n",
                stderr="exact backend failure\nunknown field=42",
                timed_out=timed_out,
            )

    backend = SandboxedChromiumBrowser(
        Sandbox(), "browser", allow_private_networks=True, allowed_domains=("127.0.0.1",)
    )
    with pytest.raises(PublicToolError) as caught:
        await backend.render(
            "http://127.0.0.1/",
            timeout_seconds=5,
            context=ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert caught.value.source_response
    data = json.loads(caught.value.source_response.excerpt)
    assert data["stderr"] == "exact backend failure\nunknown field=42"
    assert data["stdout"] == "partial DOM\n"
    assert data["exit_code"] == 17 and data["timed_out"] is timed_out


@pytest.mark.asyncio
async def test_host_browser_launch_exception_preserves_os_error(tmp_path: Path) -> None:
    class Browser(CdpChromiumBrowser):
        async def _start_browser(self, profile: Path):  # type: ignore[override]
            raise FileNotFoundError("Fixture executable does not exist: fixture-browser.exe")

    with pytest.raises(PublicToolError) as caught:
        await Browser(
            "fixture-browser.exe", allow_private_networks=True, allowed_domains=("127.0.0.1",)
        ).render(
            "http://127.0.0.1/",
            timeout_seconds=5,
            context=ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert caught.value.source_response
    data = json.loads(caught.value.source_response.excerpt)
    assert data["phase"] == "browser_launch" and data["exception_type"] == "FileNotFoundError"
    assert data["message"] == "Fixture executable does not exist: fixture-browser.exe"
