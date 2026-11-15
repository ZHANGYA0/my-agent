"""Recovery safety, bounded attempts and retained structured audit facts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.adapters import chromium_interaction as chromium
from my_agent.tools.adapters.media_recovery import safe_media_state, target_initialization_url
from my_agent.tools.external_protocol import BrowserInteractionResult, BrowserInteractionStep
from my_agent.tools.failures import PublicMediaToolError, ToolFailureCode
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


def _steps() -> list[BrowserInteractionStep]:
    return [
        BrowserInteractionStep(action="seek", selector="video", time_seconds=17.25),
        BrowserInteractionStep(action="screenshot", destination="frame.png"),
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/watch?v=x",
        "https://www.youtube.com.evil.org/watch?v=x",
        "https://www.youtube.com/watch?v=x&signature=secret",
        "https://www.youtube.com/embed/x",
        "https://www.youtube.com/watch?list=x",
        "http://www.youtube.com/watch?v=x",
        "https://www.youtube.com/watch?v=x&v=y",
    ],
)
def test_unknown_or_signed_urls_are_not_rewritten(url: str) -> None:
    assert target_initialization_url(url, _steps()) is None


def test_target_time_is_dynamic_and_identity_preserved() -> None:
    assert (
        target_initialization_url("https://www.youtube.com/watch?v=other&t=1s", _steps())
        == "https://www.youtube.com/watch?v=other&t=17.25s"
    )


@pytest.mark.parametrize("action", ["fill", "click", "submit", "download"])
def test_mutating_sequence_cannot_be_rebuilt(action: str) -> None:
    steps = [BrowserInteractionStep(action=action, selector="x"), *_steps()]  # type: ignore[arg-type]
    assert target_initialization_url("https://www.youtube.com/watch?v=other", steps) is None


def test_media_state_excludes_remote_text_secrets_and_unbounded_numbers() -> None:
    state = safe_media_state(
        {
            "actual_seconds": 7,
            "ready_state": 1,
            "paused": True,
            "duration_seconds": float("inf"),
            "media_error": "SECRET",
            "url": "https://example.org?key=SECRET",
            "buffered_ranges": [[0, 2], [5, 3], [0, "SECRET"]],
        }
    )
    assert state == {
        "actual_seconds": 7,
        "ready_state": 1,
        "paused": True,
        "buffered_ranges": [[0, 2]],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["recover", "second_failure", "budget", "unsupported"])
async def test_recovery_is_bounded_and_failure_survives_success(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
) -> None:
    clock = [100.0]
    monkeypatch.setattr(chromium, "monotonic", lambda: clock[0])
    calls: list[tuple[str, dict[str, Any]]] = []
    progress: list[ToolProgress] = []

    async def report(item: ToolProgress) -> None:
        progress.append(item)

    async def once(
        self: object,
        url: str,
        steps: object,
        **kwargs: Any,
    ) -> BrowserInteractionResult:
        calls.append((url, kwargs))
        if len(calls) == 1 or mode == "second_failure":
            clock[0] += 91 if mode == "budget" else 1
            code = (
                ToolFailureCode.MEDIA_FRAME_TIMEOUT
                if mode == "unsupported"
                else ToolFailureCode.MEDIA_SEEK_TIMEOUT
            )
            raise PublicMediaToolError(code, {"ready_state": 1})
        return BrowserInteractionResult(
            url=url,
            title="test",
            html="",
            path="frame.png",
            capture_verification="media_frame_verified",
        )

    monkeypatch.setattr(chromium.SandboxedChromiumInteraction, "_interact_once", once)
    backend = chromium.SandboxedChromiumInteraction(None, "browser", "node")  # type: ignore[arg-type]
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path, progress_reporter=report)
    if mode == "recover":
        result = await backend.interact(
            "https://www.youtube.com/watch?v=other",
            _steps(),
            timeout_seconds=110,
            max_bytes=1000,
            context=context,
        )
        assert result.path == "frame.png"
        assert len(calls) == 2 and calls[1][0].endswith("&t=17.25s")
        assert calls[1][1]["timeout_seconds"] == 109
        assert [p.diagnostics["outcome"] for p in progress] == [
            "started",
            "failed",
            "started",
            "started",
            "completed",
        ]
    else:
        with pytest.raises(PublicMediaToolError):
            await backend.interact(
                "https://www.youtube.com/watch?v=other",
                _steps(),
                timeout_seconds=110,
                max_bytes=1000,
                context=context,
            )
        assert len(calls) == (2 if mode == "second_failure" else 1)
    assert any(p.diagnostics.get("error_code") for p in progress)


@pytest.mark.asyncio
async def test_process_audit_is_sanitized_before_unified_logging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    secret = "REMOTE-SECRET-NOT-A-PLAYER-FACT"

    async def allow(*args: object, **kwargs: object) -> None:
        pass

    class Sandbox(LocalProcessSandbox):
        async def execute(self, request: CommandRequest) -> CommandResult:
            records: list[dict[str, Any]] = [
                {
                    "stage": "seek",
                    "outcome": "failed",
                    "error_code": "MEDIA_SEEK_TIMEOUT",
                    "state": {"actual_seconds": 7, "url": secret, "media_error": secret},
                },
                {"stage": {}, "outcome": "failed", "error_code": secret},
                {"stage": "seek", "outcome": "failed", "error_code": [secret]},
            ]
            return CommandResult(
                exit_code=0,
                stdout=json.dumps(
                    {
                        "url": "https://example.org",
                        "title": "test",
                        "html": "",
                    }
                ),
                stderr="\n".join("MY_AGENT_MEDIA_AUDIT " + json.dumps(row) for row in records),
            )

    monkeypatch.setattr(chromium, "validate_network_target", allow)
    progress: list[ToolProgress] = []

    async def report(item: ToolProgress) -> None:
        progress.append(item)

    backend = chromium.SandboxedChromiumInteraction(Sandbox(tmp_path), "x", "y")
    await backend.interact(
        "https://example.org",
        _steps()[:1],
        timeout_seconds=55,
        max_bytes=1000,
        context=ToolExecutionContext(run_id=uuid4(), workspace=tmp_path, progress_reporter=report),
    )
    serialized = json.dumps([item.model_dump(mode="json") for item in progress])
    assert secret not in serialized
    assert any(item.diagnostics.get("state") == {"actual_seconds": 7} for item in progress)


@pytest.mark.asyncio
async def test_html_failure_does_not_erase_existing_screenshot_fact(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def once(
        self: object,
        url: str,
        steps: object,
        **kwargs: Any,
    ) -> BrowserInteractionResult:
        raise chromium.PublicToolError(ToolFailureCode.SOURCE_RESPONSE_TRUNCATED)

    # A file's presence is not asserted to prove its frame or this attempt created it.
    (tmp_path / "frame.png").write_bytes(b"preexisting fixture")
    monkeypatch.setattr(chromium.SandboxedChromiumInteraction, "_interact_once", once)
    progress: list[ToolProgress] = []

    async def report(item: ToolProgress) -> None:
        progress.append(item)

    backend = chromium.SandboxedChromiumInteraction(None, "x", "y")  # type: ignore[arg-type]
    with pytest.raises(chromium.PublicToolError):
        await backend.interact(
            "https://example.org",
            _steps(),
            timeout_seconds=55,
            max_bytes=1000,
            context=ToolExecutionContext(
                run_id=uuid4(), workspace=tmp_path, progress_reporter=report
            ),
        )
    facts = progress[-1].diagnostics
    assert facts["artifact_status"] == "file_present_not_delivered"
    assert facts["artifact_path"] == "frame.png"
    assert "capture_verification" not in facts
