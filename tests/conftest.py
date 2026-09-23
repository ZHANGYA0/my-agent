"""测试默认不读取开发者本机的 ~/.my-agent/settings.json。"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_user_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    config = tmp_path_factory.mktemp("user-settings") / "settings.json"
    monkeypatch.setattr("my_agent.composition.settings.settings_file", lambda: config)
    monkeypatch.setattr("my_agent.composition.user_config.settings_file", lambda: config)
