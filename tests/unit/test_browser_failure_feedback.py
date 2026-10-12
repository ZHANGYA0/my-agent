from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.domain.models import ToolCall
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.adapters.chromium_interaction import (
    _MEDIA_ERROR_CODES,
    SandboxedChromiumInteraction,
)
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError, _public_error_summary
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class _FailedMediaSandbox:
    def __init__(self, code: str) -> None:
        self.code = code

    def workspace_path(self, path: Path) -> str:
        return str(path)

    async def execute(self, request: CommandRequest) -> CommandResult:
        return CommandResult(exit_code=1, stdout=json.dumps({
            "error_code": self.code,
            "media_state": {"requested_seconds": 12.5, "actual_seconds": 0,
                            "ready_state": 0, "secret": "PRIVATE-BROWSER-SECRET",
                            "duration_seconds": "PRIVATE-BROWSER-SECRET",
                            "network_state": float("nan"), "media_error": True},
        }), stderr="PRIVATE-BROWSER-SECRET")


@pytest.mark.asyncio
@pytest.mark.parametrize("code", sorted(_MEDIA_ERROR_CODES))
async def test_known_media_failure_survives_safe_executor_boundary(
    tmp_path: Path, code: str,
) -> None:
    backend = SandboxedChromiumInteraction(
        _FailedMediaSandbox(code), "browser", "node", allow_private_networks=True,
        allowed_domains=("127.0.0.1",),
    )
    executor = DefaultToolExecutor(ToolRegistry([BrowserInteractTool(backend)]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(ToolCall(call_id="capture", name="browser_interact", arguments={
            "url": "http://127.0.0.1/training", "steps": [
                {"action": "seek", "selector": "video", "time_seconds": 12.5},
            ],
        }), ToolExecutionContext(run_id=uuid4(), workspace=tmp_path))
    summary = caught.value.public_summary
    assert code in summary
    assert '"requested_seconds": 12.5' in summary
    assert '"actual_seconds": 0' in summary
    assert "PRIVATE-BROWSER-SECRET" not in summary
    assert "NaN" not in summary and '"media_error"' not in summary
    cause = caught.value.__cause__
    assert isinstance(cause, Exception)
    cause.args = ("PRIVATE-BROWSER-SECRET",)
    assert _public_error_summary(cause) == summary


@pytest.mark.asyncio
async def test_arbitrary_media_failure_does_not_become_trusted_public_text(tmp_path: Path) -> None:
    backend = SandboxedChromiumInteraction(
        _FailedMediaSandbox("MEDIA_PRIVATE-BROWSER-SECRET"), "browser", "node",
        allow_private_networks=True, allowed_domains=("127.0.0.1",),
    )
    executor = DefaultToolExecutor(ToolRegistry([BrowserInteractTool(backend)]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(ToolCall(call_id="capture", name="browser_interact", arguments={
            "url": "http://127.0.0.1/training", "steps": [{"action": "wait", "wait_ms": 0}],
        }), ToolExecutionContext(run_id=uuid4(), workspace=tmp_path))
    assert caught.value.public_summary == "The tool failed during execution."
