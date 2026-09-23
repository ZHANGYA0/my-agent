from __future__ import annotations

from pydantic import SecretStr

from my_agent.composition.settings import Settings
from my_agent.models.providers.deepseek import (
    DEEPSEEK_BASE_URL,
    DEEPSEEK_DEFAULT_MODEL,
    DeepSeekResponsesProvider,
)


def test_deepseek_defaults_are_built_in_without_storing_credentials() -> None:
    settings = Settings(
        provider="deepseek",
        deepseek_api_key=SecretStr("test-only-key"),
    )
    provider = DeepSeekResponsesProvider("test-only-key")

    assert DEEPSEEK_BASE_URL == "https://api.deepseek.com"
    assert DEEPSEEK_DEFAULT_MODEL == "deepseek-v4-pro"
    assert settings.resolved_model == "deepseek-v4-pro"
    assert provider.name == "deepseek"
    assert provider.capabilities.reasoning_effort is True


def test_explicit_model_overrides_provider_default() -> None:
    settings = Settings(provider="deepseek", model="another-model")
    assert settings.resolved_model == "another-model"
