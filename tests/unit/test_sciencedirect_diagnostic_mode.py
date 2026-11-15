"""Guard the lower-interference diagnostic; no browser or external service calls."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.capture_sciencedirect_manual_click import Capture, clean


@pytest.mark.parametrize("operation", ["fo", "flow", "i", "pat", "ci"])
def test_verification_path_suffix_is_not_exposed(operation: str) -> None:
    record = {
        "url": f"https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/{operation}/opaque-validation-value",
        "status": 200,
        "utc": "2026-10-19T07:33:07Z",
    }
    sanitized = clean(record)
    assert sanitized["url"].endswith(f"/{operation}/[REDACTED verification path suffix]")
    assert "opaque-validation-value" not in sanitized["url"]
    assert sanitized["status"] == record["status"]
    assert sanitized["utc"] == record["utc"]


@pytest.mark.asyncio
async def test_network_only_does_not_enable_console_or_inject_scripts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture = Capture(None, tmp_path, network_only=True)
    calls: list[str] = []

    async def send(method: str, params: Any = None, session: str = "") -> dict[str, Any]:
        calls.append(method)
        return {}

    monkeypatch.setattr(capture, "send", send)
    try:
        await capture.configure()
    finally:
        capture.stream.close()
    assert calls == ["Network.enable", "Page.enable"]
    event = json.loads((tmp_path / "events.jsonl").read_text("utf-8"))
    assert event["data"]["console_observation"] is False
    assert event["data"]["script_injection"] is False
    assert event["data"]["child_target_autoattach"] is False


@pytest.mark.asyncio
async def test_network_configuration_failure_is_not_reported_as_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture = Capture(None, tmp_path, network_only=True)

    async def fail(method: str, params: Any = None, session: str = "") -> dict[str, Any]:
        raise RuntimeError("Local simulated Network.enable failure")

    monkeypatch.setattr(capture, "send", fail)
    try:
        with pytest.raises(RuntimeError, match="Local simulated"):
            await capture.configure()
    finally:
        capture.stream.close()
    event = json.loads((tmp_path / "events.jsonl").read_text("utf-8"))
    assert event["event"] == "observer.configure_error"
