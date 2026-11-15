"""The real-model smoke tool must fail before side effects when no key is available."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import verify_api_capture


@pytest.mark.asyncio
async def test_missing_key_on_posix_does_not_read_windows_registry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(verify_api_capture, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(
        verify_api_capture, "Settings", lambda **_kwargs: SimpleNamespace(deepseek_api_key=None)
    )
    output = tmp_path / "real-model-capture"
    with pytest.raises(ValueError, match="DeepSeek API key is required"):
        await verify_api_capture.verify(output)
    assert not output.exists()
