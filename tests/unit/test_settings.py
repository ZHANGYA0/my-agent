from decimal import Decimal

import pytest
from pydantic import ValidationError

from my_agent.composition.settings import Settings
from my_agent.domain.models import ModelPricing, RunBudget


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
