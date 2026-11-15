"""Local-only integration: real browser + worker + shared tool interfaces."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from scripts.verify_browser_sessions import executable, verify


@pytest.mark.asyncio
async def test_real_shared_browser_lifecycle_and_optional_handoff(tmp_path: Path) -> None:
    if shutil.which("node") is None:
        pytest.skip("Node is unavailable")
    try:
        executable()
    except RuntimeError:
        pytest.skip("Chrome/Edge is unavailable")
    report = await verify(tmp_path)
    assert report["passed"]
    if report.get("headless_handoff_rejected"):
        assert report["human_exclusive_control"] is None
        assert report["resume_reads_without_replay"] is None
    else:
        assert report["human_exclusive_control"] is True
        assert report["resume_reads_without_replay"] is True
