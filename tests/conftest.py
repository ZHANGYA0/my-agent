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
    monkeypatch.setattr(
        "my_agent.composition.model_catalog.models_file", lambda: config.with_name("models.json")
    )
    # Synthetic SDK/API fixtures must never enter the developer's real archive.
    monkeypatch.setenv("MY_AGENT_PHOENIX_ENABLED", "false")
    monkeypatch.setenv("MY_AGENT_PHOENIX_CAPTURE_CONTENT", "false")
    monkeypatch.setenv("MY_AGENT_PHOENIX_CAPTURE_HTTP", "false")
    monkeypatch.setenv(
        "MY_AGENT_API_CAPTURE_DIRECTORY",
        str(tmp_path_factory.mktemp("api-capture")),
    )
    # Tests must not silently inherit a developer's logged-in providers or search
    # services. Individual environment-loading tests set the exact values they need
    # after this fixture runs.
    for name in (
        "EXA_API_KEY",
        "MY_AGENT_ANTHROPIC_API_KEY",
        "MY_AGENT_COMPATIBLE_API_KEY",
        "MY_AGENT_COMPATIBLE_BASE_URL",
        "MY_AGENT_DEEPSEEK_API_KEY",
        "MY_AGENT_EXA_API_KEY",
        "MY_AGENT_MODEL",
        "MY_AGENT_NETWORK_ALLOWED_DOMAINS",
        "MY_AGENT_ALLOW_PRIVATE_NETWORK_TOOLS",
        "MY_AGENT_OPENAI_API_KEY",
        "MY_AGENT_PROVIDER",
        "MY_AGENT_VOLCENGINE_API_KEY",
        "MY_AGENT_WEB_SEARCH_BACKEND",
        "MY_AGENT_WEB_SEARCH_ENDPOINT",
    ):
        monkeypatch.delenv(name, raising=False)
