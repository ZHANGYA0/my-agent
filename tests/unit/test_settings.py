from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.composition.user_config import system_database_url
from my_agent.domain.models import ModelPricing, RunBudget


def _use_settings_file(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr("my_agent.composition.settings.settings_file", lambda: path)


def test_settings_load_user_json_and_ignore_project_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(
        "MY_AGENT_PROVIDER=openai\nMY_AGENT_WORKSPACE=./workspace\n",
        encoding="utf-8",
    )
    config = tmp_path / "settings.json"
    config.write_text(
        '{"provider":"deepseek","workspace":"D:/should-be-ignored","model":"custom-model"}',
        encoding="utf-8",
    )
    _use_settings_file(monkeypatch, config)
    monkeypatch.chdir(project)
    monkeypatch.delenv("MY_AGENT_PROVIDER", raising=False)
    monkeypatch.delenv("MY_AGENT_MODEL", raising=False)
    monkeypatch.delenv("MY_AGENT_WORKSPACE", raising=False)

    settings = Settings()

    assert settings.provider == "deepseek"
    assert settings.model == "custom-model"
    assert settings.workspace == project.resolve()


def test_environment_overrides_user_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "settings.json"
    config.write_text('{"provider":"deepseek","max_turns":4}', encoding="utf-8")
    _use_settings_file(monkeypatch, config)
    monkeypatch.setenv("MY_AGENT_PROVIDER", "demo")

    settings = Settings()

    assert settings.provider == "demo"
    assert settings.max_turns == 4


def test_constructor_overrides_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "settings.json"
    config.write_text('{"provider":"deepseek"}', encoding="utf-8")
    _use_settings_file(monkeypatch, config)
    monkeypatch.setenv("MY_AGENT_PROVIDER", "openai")

    settings = Settings(provider="anthropic")

    assert settings.provider == "anthropic"


def test_default_database_url_is_the_system_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr("my_agent.composition.user_config.system_home", lambda: home)
    monkeypatch.delenv("MY_AGENT_DATABASE_URL", raising=False)

    assert Settings().database_url == system_database_url()


def test_relative_workspace_from_environment_uses_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MY_AGENT_WORKSPACE", "workspace")
    (tmp_path / "workspace").mkdir()

    assert Settings().workspace == (tmp_path / "workspace").resolve()


def test_settings_require_complete_versioned_pricing() -> None:
    with pytest.raises(ValidationError, match="Pricing requires version"):
        Settings(pricing_version="v1")


def test_cost_limit_requires_pricing_and_bounded_output() -> None:
    with pytest.raises(ValidationError, match="versioned pricing"):
        Settings(max_cost_usd=Decimal("0.01"), max_output_tokens_per_call=10)
    with pytest.raises(ValidationError, match="max_output_tokens_per_call"):
        RunBudget(
            max_cost_usd=Decimal("0.01"),
            pricing=ModelPricing(
                version="v1",
                input_usd_per_million_tokens=Decimal("1"),
                output_usd_per_million_tokens=Decimal("2"),
            ),
        )


def test_complete_cost_configuration_is_accepted() -> None:
    settings = Settings(
        max_cost_usd=Decimal("0.01"),
        max_output_tokens_per_call=100,
        pricing_version="catalog-2026-09",
        input_usd_per_million_tokens=Decimal("1"),
        output_usd_per_million_tokens=Decimal("2"),
    )

    assert settings.pricing_version == "catalog-2026-09"


def test_compaction_output_limit_is_independent_of_regular_calls() -> None:
    settings = Settings(max_output_tokens_per_call=2_048)

    assert settings.compaction_max_output_tokens == 4_096
    assert Settings(compaction_max_output_tokens=8_192).compaction_max_output_tokens == 8_192
    with pytest.raises(ValidationError, match="compaction_max_output_tokens"):
        Settings(compaction_max_output_tokens=0)


def test_external_tool_settings_are_explicit_and_default_private_network_off() -> None:
    settings = Settings(
        browser_executable="browser-test",
        mcp_servers=[
            {
                "name": "local-fixture",
                "executable": "python",
                "arguments": ["server.py"],
                "protocol_version": "2025-11-25",
            }
        ],
    )

    assert settings.allow_private_network_tools is False
    assert settings.network_allowed_domains == []
    assert settings.browser_executable == "browser-test"
    assert settings.mcp_servers[0].name == "local-fixture"
    assert settings.mcp_servers[0].protocol_version == "2025-11-25"


def test_secret_definitions_are_masked_and_scoped() -> None:
    plaintext = "SETTINGS-SECRET-MUST-BE-MASKED"
    settings = Settings(
        network_allowed_domains=["api.example.test"],
        secret_definitions=[
            {
                "name": "service",
                "value": plaintext,
                "allowed_tools": ["web_fetch"],
                "allowed_domains": ["api.example.test"],
            }
        ],
    )

    assert plaintext not in repr(settings.secret_definitions)
    assert settings.secret_definitions[0].allowed_tools == ["web_fetch"]


def test_compatible_provider_requires_explicit_safe_endpoint_and_model() -> None:
    with pytest.raises(ValidationError, match="requires compatible_base_url and model"):
        Settings(provider="compatible")
    with pytest.raises(ValidationError, match="must not contain credentials"):
        Settings(
            provider="compatible",
            model="local-model",
            compatible_base_url="http://user:secret@127.0.0.1/v1",
        )

    marker = "LOCAL-COMPATIBLE-KEY-MUST-STAY-MASKED"
    settings = Settings(
        provider="compatible",
        model="local-model",
        compatible_base_url="http://127.0.0.1:11434/v1",
        compatible_api_key=marker,
    )

    assert settings.resolved_model == "local-model"
    assert marker not in repr(settings)

    routed_settings = Settings().model_copy(
        update={"provider": "compatible", "model": "local-model"}
    )
    with pytest.raises(ValueError, match="MY_AGENT_COMPATIBLE_BASE_URL"):
        build_provider(routed_settings)
