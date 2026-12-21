from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from my_agent.composition.bootstrap import build_container
from my_agent.composition.model_catalog import CatalogModel, ModelCatalog
from my_agent.composition.settings import Settings
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.domain.models import ModelInputItem, ModelRequest, ModelRoute
from my_agent.models.errors import ModelProviderError
from my_agent.models.protocol import ModelProvider
from my_agent.models.routing import RouteCandidate, RoutedModelProvider


def request(model: str, count: int = 1, tool: str = "view_image") -> ModelRequest:
    ref = {
        "image_input": {
            "source_path": "/not-read.png",
            "width": 3200,
            "height": 2400,
            "total_bytes": 100,
            "sha256": "a" * 64,
        }
    }
    content = {"document_images": [ref] * count} if tool == "read_document" else ref
    items = [
        ModelInputItem.tool_result(str(i), tool, json.dumps(content))
        for i in range(1 if tool == "read_document" else count)
    ]
    return ModelRequest(model=model, instructions="test", items=items)


@pytest.mark.parametrize("tool", ["view_image", "view_pdf_page", "read_document"])
def test_model_override_and_unconfigured_fallback_without_changing_history(tool: str) -> None:
    estimator = HeuristicTokenEstimator(image_token_budgets={"flash": 1024})
    original = request("flash", count=3, tool=tool)
    before = original.model_dump()
    default = HeuristicTokenEstimator().estimate_request(original)
    assert estimator.estimate_request(original) == default - 3 * (8192 - 1024)
    assert original.model_dump() == before
    other = original.model_copy(update={"model": "unknown"})
    assert estimator.estimate_request(other) == HeuristicTokenEstimator().estimate_request(other)
    # Without a model identity (e.g. item-level recovery), preserve conservative fallback.
    assert estimator.estimate_items(original.items) == (
        HeuristicTokenEstimator().estimate_items(original.items)
    )


def test_provider_scope_and_strict_configuration() -> None:
    a = Settings(provider="deepseek")
    b = Settings(provider="volcengine")
    catalog = ModelCatalog.model_validate(
        {
            "providers": {
                provider: {
                    "api": "openai-responses",
                    "baseUrl": "https://offline.invalid",
                    "models": [{"id": "flash", "imageTokens": value}],
                }
                for provider, value in [("deepseek", 1024), ("volcengine", 16384)]
            }
        }
    )
    a._model_catalog = b._model_catalog = catalog
    assert a.resolved_image_token_budgets == {"flash": 1024}
    assert b.resolved_image_token_budgets == {"flash": 16384}
    assert CatalogModel(id="unknown").image_tokens == 8192
    for value in (0, -1, True, "1024", 1.5):
        with pytest.raises(ValidationError):
            CatalogModel(id="flash", imageTokens=value)


def test_route_auto_budget_is_conservative_and_target_budget_is_used() -> None:
    routes = [
        ModelRoute(route_id=name, catalog_version="v1", provider=name, model="same")
        for name in ("deepseek", "volcengine")
    ]
    budgets = {"deepseek": {"same": 1024}, "volcengine": {"same": 16384}}
    settings = Settings(model_routes=routes)
    settings._model_catalog = ModelCatalog.model_validate(
        {
            "providers": {
                name: {
                    "api": "openai-responses",
                    "baseUrl": "https://offline.invalid",
                    "models": [{"id": "same", "imageTokens": value["same"]}],
                }
                for name, value in budgets.items()
            }
        }
    )
    assert settings.resolved_image_token_budgets == {
        "auto": 16384,
        "same": 16384,
        "deepseek": 1024,
        "volcengine": 16384,
    }
    router = RoutedModelProvider(
        [RouteCandidate(route, cast(ModelProvider, object())) for route in routes],
        image_token_budgets=budgets,
    )
    source = request("auto").model_copy(update={"estimated_input_tokens": 99999})
    assert router._check_capacity(routes[0], source).estimated_input_tokens == (
        HeuristicTokenEstimator(image_token_budgets={"same": 1024}).estimate_request(
            source.model_copy(update={"model": "same"})
        )
    )
    with pytest.raises(ModelProviderError, match="context budget"):
        router._check_capacity(routes[1], source)


@pytest.mark.asyncio
async def test_user_file_loaded_and_wired_into_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "provider": "demo",
            }
        )
    )
    catalog_file = tmp_path / "models.json"
    catalog_file.write_text(
        json.dumps(
            {
                "providers": {
                    "demo": {
                        "api": "openai-responses",
                        "baseUrl": "https://offline.invalid",
                        "models": [{"id": "test", "imageTokens": 1024}],
                    }
                }
            }
        )
    )
    monkeypatch.setattr("my_agent.composition.model_catalog.models_file", lambda: catalog_file)
    monkeypatch.setattr("my_agent.composition.settings.settings_file", lambda: settings_file)
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        database_url=f"sqlite+aiosqlite:///{tmp_path.as_posix()}/test.db",
    )
    container = await build_container(settings)
    try:
        source = request("test")
        assert container.runtime._token_estimator.estimate_request(source) == (
            HeuristicTokenEstimator(image_token_budgets={"test": 1024}).estimate_request(source)
        )
    finally:
        await container.close()
