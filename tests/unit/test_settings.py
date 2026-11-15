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


def test_extended_run_budget_accepts_200_turns_and_30_minutes() -> None:
    settings = Settings(max_turns=200, max_wall_time_seconds=1800)
    budget = RunBudget(
        max_turns=settings.max_turns,
        max_wall_time_seconds=settings.max_wall_time_seconds,
    )
    restored = RunBudget.model_validate_json(budget.model_dump_json())

    assert restored.max_turns == 200
    assert restored.max_wall_time_seconds == 1800


def test_autonomous_run_defaults_are_consistent(tmp_path: Path) -> None:
    from my_agent.apps.api import RunBudgetInput
    from my_agent.runtime.loop import RunOptions

    for config in (Settings(), RunBudget(), RunOptions(workspace=tmp_path)):
        assert config.max_turns == 200
        assert config.max_wall_time_seconds == 18000
        assert config.terminal_synthesis_enabled is False
    api_budget = RunBudgetInput()
    assert api_budget.max_turns == 200
    assert api_budget.max_wall_time_seconds == 18000


def test_explicit_legacy_synthesis_round_trips_without_changing_old_limits() -> None:
    budget = RunBudget.model_validate(
        {
            "max_turns": 12,
            "max_wall_time_seconds": None,
            "terminal_synthesis_enabled": True,
        }
    )
    assert RunBudget.model_validate_json(budget.model_dump_json()) == budget
    assert budget.max_turns == 12
    assert budget.max_wall_time_seconds is None
    assert budget.terminal_synthesis_enabled is True


@pytest.mark.parametrize("turns", [0, 201])
def test_extended_run_budget_keeps_turn_bounds(turns: int) -> None:
    with pytest.raises(ValidationError):
        Settings(max_turns=turns)
    with pytest.raises(ValidationError):
        RunBudget(max_turns=turns)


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


def test_external_tool_settings_are_explicit_and_default_private_network_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.delenv("MY_AGENT_EXA_API_KEY", raising=False)
    monkeypatch.delenv("MY_AGENT_NETWORK_ALLOWED_DOMAINS", raising=False)
    settings = Settings(
        _env_file=None,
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
    assert settings.web_search_backend is None
    assert settings.browser_executable == "browser-test"
    assert settings.mcp_servers[0].name == "local-fixture"
    assert settings.mcp_servers[0].protocol_version == "2025-11-25"


def test_searxng_search_backend_requires_endpoint() -> None:
    with pytest.raises(ValidationError, match="requires web_search_endpoint"):
        Settings(web_search_backend="searxng")


def test_exa_search_backend_requires_secret_and_auto_selects_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.delenv("MY_AGENT_EXA_API_KEY", raising=False)
    with pytest.raises(ValidationError, match="requires exa_api_key"):
        Settings(_env_file=None, web_search_backend="exa")
    with pytest.raises(ValidationError, match="exa_api_key must not be empty"):
        Settings(exa_api_key=" ")
    settings = Settings(exa_api_key="test-secret")
    assert settings.resolved_web_search_backend == "exa"
    assert "test-secret" not in repr(settings)
    legacy = Settings(
        exa_api_key="test-secret", web_search_endpoint="https://search.example/search"
    )
    explicit = Settings(
        exa_api_key="test-secret",
        web_search_backend="exa",
        web_search_endpoint="https://search.example/search",
    )
    assert legacy.resolved_web_search_backend == "searxng"
    assert explicit.resolved_web_search_backend == "exa"


def test_exa_standard_environment_variable_is_supported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EXA_API_KEY", "standard-key")
    monkeypatch.delenv("MY_AGENT_EXA_API_KEY", raising=False)
    settings = Settings()
    assert settings.exa_api_key is not None
    assert settings.exa_api_key.get_secret_value() == "standard-key"
    assert settings.resolved_web_search_backend == "exa"
    monkeypatch.setenv("MY_AGENT_EXA_API_KEY", "project-key")
    overridden = Settings()
    assert overridden.exa_api_key is not None
    assert overridden.exa_api_key.get_secret_value() == "project-key"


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
