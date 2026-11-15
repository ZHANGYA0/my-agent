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
        return CommandResult(
            exit_code=1,
            stdout=json.dumps(
                {
                    "error_code": self.code,
                    "media_state": {
                        "requested_seconds": 12.5,
                        "actual_seconds": 0,
                        "ready_state": 0,
                        "secret": "PRIVATE-BROWSER-SECRET",
                        "duration_seconds": "PRIVATE-BROWSER-SECRET",
                        "network_state": float("nan"),
                        "media_error": True,
                    },
                }
            ),
            stderr="PRIVATE-BROWSER-SECRET",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("code", sorted(_MEDIA_ERROR_CODES))
async def test_known_media_failure_survives_safe_executor_boundary(
    tmp_path: Path,
    code: str,
) -> None:
    backend = SandboxedChromiumInteraction(
        _FailedMediaSandbox(code),
        "browser",
        "node",
        allow_private_networks=True,
        allowed_domains=("127.0.0.1",),
    )
    executor = DefaultToolExecutor(ToolRegistry([BrowserInteractTool(backend)]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(
                call_id="capture",
                name="browser_interact",
                arguments={
                    "url": "http://127.0.0.1/training",
                    "steps": [
                        {"action": "seek", "selector": "video", "time_seconds": 12.5},
                    ],
                },
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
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
        _FailedMediaSandbox("MEDIA_PRIVATE-BROWSER-SECRET"),
        "browser",
        "node",
        allow_private_networks=True,
        allowed_domains=("127.0.0.1",),
    )
    executor = DefaultToolExecutor(ToolRegistry([BrowserInteractTool(backend)]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(
                call_id="capture",
                name="browser_interact",
                arguments={
                    "url": "http://127.0.0.1/training",
                    "steps": [{"action": "wait", "wait_ms": 0}],
                },
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert caught.value.public_summary.startswith("[BROWSER_ACTION_FAILED]")
    assert "PRIVATE-BROWSER-SECRET" not in caught.value.public_summary
    assert caught.value.source_response is not None
    assert "MEDIA_PRIVATE-BROWSER-SECRET" in caught.value.source_response.excerpt
    assert caught.value.source_response.trust == "untrusted_external"
    assert "notice" not in caught.value.source_response.model_dump()


@pytest.mark.asyncio
async def test_browser_capture_hard_limit_keeps_explicit_recovery_guidance(tmp_path: Path) -> None:
    backend = SandboxedChromiumInteraction(
        _FailedMediaSandbox("SOURCE_RESPONSE_TRUNCATED"),
        "browser",
        "node",
        allow_private_networks=True,
        allowed_domains=("127.0.0.1",),
    )
    executor = DefaultToolExecutor(ToolRegistry([BrowserInteractTool(backend)]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(
                call_id="capture-limit",
                name="browser_interact",
                arguments={"url": "http://127.0.0.1/", "steps": [{"action": "wait", "wait_ms": 0}]},
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert "not local display pagination" in caught.value.public_summary
    assert caught.value.source_response is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["exit", "timeout", "malformed", "launch"])
async def test_browser_originals_and_known_secrets_survive_all_process_failures(
    tmp_path: Path,
    mode: str,
) -> None:
    import base64
    import re

    from my_agent.tools.external_protocol import BrowserInteractionStep
    from my_agent.tools.failures import PublicToolError

    secret = 'known-browser-token-"特殊"\nline'
    original = f"Missing api_key; unexpected diagnostic preserved; token={secret}"

    class Sandbox:
        def workspace_path(self, path: Path) -> str:
            return str(path)

        async def execute(self, request: CommandRequest) -> CommandResult:
            assert request.stdin
            encoded = re.findall(r"Buffer.from\('([^']+)', 'base64'\)", request.stdin)[-1]
            assert json.loads(base64.b64decode(encoded))["steps"][0]["value"] == secret
            if mode == "launch":
                raise FileNotFoundError(original)
            return CommandResult(
                exit_code=0 if mode == "malformed" else 1,
                stdout=original if mode == "malformed" else json.dumps({"message": original}),
                stderr="MY_AGENT_BROWSER_PROGRESS "
                + json.dumps(
                    {
                        "phase": "step",
                        "step_index": 2,
                        "action": "click",
                        "selector": "#missing",
                        "completed_steps": 1,
                    }
                )
                + "\n"
                + original
                + "\n"
                + encoded,
                timed_out=mode == "timeout",
            )

    backend = SandboxedChromiumInteraction(
        Sandbox(), "browser", "node", allow_private_networks=True, allowed_domains=("127.0.0.1",)
    )
    with pytest.raises(PublicToolError) as caught:
        await backend.interact(
            "http://127.0.0.1/",
            [
                BrowserInteractionStep(
                    action="fill",
                    selector="#name",
                    value=secret,
                    sensitive_value=True,
                )
            ],
            timeout_seconds=5,
            max_bytes=200_000,
            context=ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    evidence = caught.value.source_response
    assert evidence and evidence.credentials_redacted and not evidence.truncated
    data = json.loads(evidence.excerpt)
    assert "Missing api_key" in evidence.excerpt
    assert "unexpected diagnostic preserved" in evidence.excerpt
    assert secret not in evidence.excerpt and "known-browser-token" not in evidence.excerpt
    assert "[REDACTED]" in evidence.excerpt
    if mode in {"exit", "timeout"}:
        assert data["execution"]["step_index"] == 2
        assert data["timed_out"] == (mode == "timeout")
        assert "Buffer.from" not in data["stderr"]


@pytest.mark.asyncio
async def test_long_browser_error_is_complete_before_context_delivery(tmp_path: Path) -> None:
    from my_agent.tools.results import LocalToolResultStore

    original = "BEGIN\n" + "long original browser diagnostic\n" * 15_000 + "TAIL-MARKER"

    class Sandbox(_FailedMediaSandbox):
        async def execute(self, request: CommandRequest) -> CommandResult:
            return CommandResult(exit_code=1, stdout="", stderr=original)

    result_store = LocalToolResultStore(tmp_path / "results")
    executor = DefaultToolExecutor(
        ToolRegistry(
            [
                BrowserInteractTool(
                    SandboxedChromiumInteraction(
                        Sandbox("unused"),
                        "browser",
                        "node",
                        allow_private_networks=True,
                        allowed_domains=("127.0.0.1",),
                    ),
                )
            ]
        ),
        result_store=result_store,
    )
    run_id = uuid4()
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(
                call_id="long-error",
                name="browser_interact",
                arguments={"url": "http://127.0.0.1/", "steps": [{"action": "wait", "wait_ms": 0}]},
            ),
            ToolExecutionContext(run_id=run_id, workspace=tmp_path),
        )
    # Full original goes to the framework; only context assembly may paginate.
    output = json.loads(caught.value.output or "{}")
    assert output["source_response"]["truncated"] is False
    assert json.loads(output["source_response"]["excerpt"])["stderr"] == original
    assert len(caught.value.artifact_ids) == 1
