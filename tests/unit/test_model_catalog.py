from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image
from typer.testing import CliRunner

from my_agent.apps.cli import app
from my_agent.composition.bootstrap import build_container, build_provider
from my_agent.composition.model_catalog import CatalogModel, load_model_catalog
from my_agent.composition.settings import Settings
from my_agent.domain.models import ModelInputItem, ModelRequest, RunState
from my_agent.models.providers.deepseek import DeepSeekResponsesProvider


@pytest.fixture
def catalog_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "models.json"
    monkeypatch.setattr("my_agent.composition.model_catalog.models_file", lambda: path)
    return path


def write_catalog(path: Path, **overrides: object) -> None:
    provider = {
        "api": "openai-completions",
        "baseUrl": "https://models.example.test/v1",
        "apiKey": "$CATALOG_TEST_KEY",
        "models": [
            {"id": "text-model"},
            {
                "id": "vision-model",
                "input": ["text", "image"],
                "contextWindow": 1_048_576,
                "maxTokens": 256_000,
            },
        ],
        **overrides,
    }
    path.write_text(json.dumps({"providers": {"coding-plan": provider}}), encoding="utf-8")


def test_output_fallback_only_applies_when_model_limit_is_omitted() -> None:
    assert CatalogModel(id="unknown").default_output_tokens == 4096
    configured = CatalogModel(id="known", contextWindow=131072, maxTokens=65536)
    assert configured.default_output_tokens == 65536


def test_observe_accepts_image_tokens_and_hides_invalid_config(
    catalog_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_catalog(catalog_file, models=[{"id": "vision", "imageTokens": 2048}])
    assert Settings().model_catalog.providers["coding-plan"].models[0].image_tokens == 2048
    monkeypatch.setenv("MY_AGENT_VOLCENGINE_API_KEY", "secret-marker")
    write_catalog(catalog_file, models=[{"id": "vision", "imageTokens": -1}])
    with pytest.raises(ValueError, match="imageTokens") as error:
        Settings()
    assert "secret-marker" not in str(error.value)
    assert "input_value=" not in str(error.value)


def test_custom_selection_and_settings_precedence(
    catalog_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_catalog(catalog_file)
    settings_path = catalog_file.with_name("settings.json")
    settings_path.write_text('{"provider":"coding-plan", "model":"vision-model"}')
    monkeypatch.setattr("my_agent.composition.settings.settings_file", lambda: settings_path)
    assert Settings().resolved_model == "vision-model"
    monkeypatch.setenv("MY_AGENT_MODEL", "text-model")
    assert Settings().resolved_model == "text-model"
    assert Settings(model="vision-model").resolved_model == "vision-model"
    monkeypatch.delenv("MY_AGENT_MODEL")
    assert Settings(provider="coding-plan", model=None).resolved_model == "text-model"
    assert Settings(provider="demo").provider == "demo"
    assert "_model_catalog" not in Settings().model_dump_json()


@pytest.mark.parametrize("reference", ["$CATALOG_TEST_KEY", "${CATALOG_TEST_KEY}"])
def test_environment_credentials_resolve_only_for_selected_provider(
    catalog_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    reference: str,
) -> None:
    write_catalog(catalog_file, apiKey=reference)
    monkeypatch.delenv("CATALOG_TEST_KEY", raising=False)
    settings = Settings(provider="coding-plan")
    assert build_provider(Settings(provider="demo")).name == "demo"
    with pytest.raises(ValueError, match="CATALOG_TEST_KEY"):
        build_provider(settings)
    monkeypatch.setenv("CATALOG_TEST_KEY", "secret-marker")
    assert "secret-marker" not in repr(settings.model_catalog)
    assert "secret-marker" not in settings.model_dump_json()
    assert build_provider(settings).name == "coding-plan"


@pytest.mark.parametrize("provider,model", [("missing", None), ("coding-plan", "missing")])
def test_selection_errors_do_not_fall_back_to_demo(
    catalog_file: Path,
    provider: str,
    model: str | None,
) -> None:
    write_catalog(catalog_file)
    with pytest.raises(ValueError, match=r"models\.json"):
        Settings(provider=provider, model=model)


@pytest.mark.parametrize(
    "overrides",
    [
        {"api": "unsupported"},
        {"baseUrl": "http://user:secret-marker@example.test/v1"},
        {"baseUrl": "relative/path"},
        {"models": []},
        {"models": [{"id": "same"}, {"id": "same"}]},
        {"models": [{"id": "bad", "maxTokens": 0}]},
        {"models": [{"id": "bad", "contextWindow": 4096, "maxTokens": 8192}]},
        {"models": [{"id": "bad", "input": ["video"]}]},
    ],
)
def test_invalid_catalog_reports_fields_without_echoing_secrets(
    catalog_file: Path,
    overrides: dict[str, object],
) -> None:
    write_catalog(catalog_file, **{"apiKey": "secret-marker", **overrides})
    with pytest.raises(ValueError, match=r"Invalid models\.json") as error:
        load_model_catalog()
    assert "secret-marker" not in str(error.value)


def test_missing_and_malformed_file(catalog_file: Path) -> None:
    assert load_model_catalog().providers == {}
    catalog_file.write_text('{"apiKey":"secret-marker",')
    with pytest.raises(ValueError) as error:
        load_model_catalog()
    assert "secret-marker" not in str(error.value)


def test_model_selection_revalidates_limits_and_preserves_catalog_snapshot(
    catalog_file: Path,
) -> None:
    write_catalog(catalog_file, apiKey=None)
    original = Settings(
        provider="coding-plan", model="vision-model", max_output_tokens_per_call=8192
    )
    with pytest.raises(ValueError, match="maxTokens"):
        original.with_model("coding-plan", "text-model")
    catalog_file.write_text('{"providers": {}}')
    selected = original.with_model("coding-plan", "vision-model")
    assert selected.model_catalog is original.model_catalog
    assert selected.resolved_model == "vision-model"


def test_catalog_is_a_startup_snapshot_and_can_override_builtin_name(catalog_file: Path) -> None:
    write_catalog(catalog_file, apiKey=None)
    initial = Settings(provider="coding-plan")
    raw = json.loads(catalog_file.read_text())
    raw["providers"]["coding-plan"]["models"] = [{"id": "replacement"}]
    raw["providers"]["deepseek"] = raw["providers"]["coding-plan"]
    catalog_file.write_text(json.dumps(raw))
    assert initial.resolved_model == "text-model"
    assert Settings(provider="coding-plan").resolved_model == "replacement"
    override = Settings(provider="deepseek")
    assert override.resolved_model == "replacement"
    assert build_provider(override).name == "deepseek"


@pytest.mark.asyncio
async def test_routes_accept_catalog_providers_and_limits(catalog_file: Path) -> None:
    write_catalog(catalog_file, apiKey=None)
    settings = Settings(
        workspace=catalog_file.parent,
        database_url=f"sqlite+aiosqlite:///{catalog_file.parent / 'events.db'}",
        model_routes=[
            {
                "route_id": "custom",
                "catalog_version": "test-v1",
                "provider": "coding-plan",
                "model": "vision-model",
            }
        ],
    )
    assert settings.resolved_model == "auto"
    container = await build_container(settings)
    try:
        assert (
            container.runtime._context_builder.build(
                RunState(run_id=uuid4(), model="auto"),
                [],
            ).max_output_tokens
            == 256_000
        )
        budget = container.runtime._provider.context_budget(
            ModelRequest(
                model="auto",
                instructions="safe",
                items=[],
                estimated_input_tokens=1,
                max_output_tokens=300_000,
            )
        )
        assert budget.context_window_tokens == 1_048_576
        assert budget.max_output_tokens == 256_000
    finally:
        await container.close()


def test_models_command_does_not_require_or_display_credentials(catalog_file: Path) -> None:
    write_catalog(catalog_file, apiKey="secret-marker")
    result = CliRunner().invoke(app, ["models"])
    assert result.exit_code == 0
    assert "coding-plan (openai-completions)" in result.stdout
    assert "vision-model" in result.stdout
    assert "secret-marker" not in result.stdout


@pytest.mark.parametrize("model_id", ["deepseek-flash", "deepseek-v4.1-flash"])
def test_deepseek_example_keeps_native_transport_and_configured_wire_model(
    monkeypatch: pytest.MonkeyPatch,
    model_id: str,
) -> None:
    example = Path(__file__).parents[2] / "examples" / "models.json"
    monkeypatch.setattr("my_agent.composition.model_catalog.models_file", lambda: example)
    monkeypatch.setenv("MY_AGENT_DEEPSEEK_API_KEY", "deepseek-test-secret")
    settings = Settings(provider="deepseek", model=model_id)
    provider = build_provider(settings)
    assert type(provider) is DeepSeekResponsesProvider
    assert provider.name == "deepseek"
    request = ModelRequest(model=model_id, instructions="test", items=[])
    assert provider._request_arguments(request)["model"] == "deepseek-flash"
    assert request.model == model_id
    assert str(provider._client.base_url).rstrip("/") == "https://api.deepseek.com"
    assert "deepseek-test-secret" not in settings.model_dump_json()


@pytest.mark.asyncio
async def test_catalog_limits_and_visual_tools_reach_runtime(catalog_file: Path) -> None:
    write_catalog(catalog_file, apiKey=None)
    settings = Settings(
        provider="coding-plan",
        model="vision-model",
        workspace=catalog_file.parent,
        database_url=f"sqlite+aiosqlite:///{catalog_file.parent / 'events.db'}",
    )
    container = await build_container(settings)
    try:
        assert container.runtime._options.model_context_window_tokens == 1_048_576
        assert container.runtime._options.max_output_tokens_per_call == 256_000
        assert (
            container.runtime._context_builder.build(
                RunState(run_id=uuid4(), model="vision-model"),
                [],
            ).max_output_tokens
            == 256_000
        )
        assert "view_image" in {tool.name for tool in container.runtime.tool_specs}
    finally:
        await container.close()
    with pytest.raises(ValueError, match="maxTokens"):
        Settings(provider="coding-plan", model="vision-model", max_output_tokens_per_call=256_001)


def test_completions_transports_hash_checked_images(catalog_file: Path) -> None:
    write_catalog(catalog_file, apiKey=None)
    provider = build_provider(Settings(provider="coding-plan", model="vision-model"))
    image_path = catalog_file.with_name("source.png")
    Image.new("RGB", (3, 3), "red").save(image_path)
    raw = image_path.read_bytes()
    item = ModelInputItem.tool_result(
        "call-image",
        "view_image",
        json.dumps(
            {
                "image_input": {
                    "source_path": str(image_path),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "media_type": "image/png",
                    "total_bytes": len(raw),
                    "width": 3,
                    "height": 3,
                }
            }
        ),
    )
    request = ModelRequest(model="vision-model", instructions="test", items=[item])
    messages = provider._request_arguments(request)["messages"]
    assert messages[-2]["role"] == "tool"
    assert messages[-1]["role"] == "user"
    assert messages[-1]["content"][-1]["image_url"]["url"].startswith("data:image/png;base64,")
    image_path.write_bytes(b"changed")
    changed = provider._request_arguments(request)["messages"]
    assert changed[-1]["role"] == "tool"
    assert "Image unavailable or changed" in changed[-1]["content"]
