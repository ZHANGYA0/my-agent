"""应用配置及 Provider 默认值解析."""

from __future__ import annotations

import json
from decimal import Decimal
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, Literal, Self, cast
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, PrivateAttr, SecretStr, model_validator
from pydantic_settings import (
    BaseSettings,
    JsonConfigSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from my_agent.composition.model_catalog import (
    BUILTIN_PROVIDERS,
    CatalogModel,
    ModelCatalog,
    load_model_catalog,
)
from my_agent.composition.user_config import settings_file, system_database_url
from my_agent.domain.models import ModelRoute
from my_agent.models.defaults import (
    ANTHROPIC_DEFAULT_MODEL,
    DEEPSEEK_DEFAULT_MODEL,
    VOLCENGINE_DEFAULT_MODEL,
)
from my_agent.tools.external_protocol import McpServerDefinition
from my_agent.tools.secrets import SecretDefinition


class UserSettingsSource(JsonConfigSettingsSource):
    """读取 `~/.my-agent/settings.json`。文件缺失时保持默认值。

    `workspace` 是当次启动的目录边界, 不从系统配置固定到某一个工程。
    """

    def __init__(self, settings_cls: type[BaseSettings]) -> None:
        super().__init__(
            settings_cls,
            json_file=settings_file(),
            json_file_encoding="utf-8",
        )

    def _read_file(self, file_path: Path | Traversable) -> dict[str, Any]:
        with file_path.open(encoding=self.json_file_encoding or "utf-8") as json_file:
            parsed = cast(object, json.load(json_file))
        if not isinstance(parsed, dict):
            raise ValueError(f"{file_path} must contain a JSON object.")
        loaded = cast(dict[str, Any], parsed)
        loaded.pop("workspace", None)
        return loaded


class Settings(BaseSettings):
    """从系统 `settings.json` 和进程环境变量读取配置.

    构造参数优先级最高, 其次是 `MY_AGENT_` 环境变量, 然后是用户目录中的 JSON。
    工程 `.env` 不参与。`SecretStr` 防止日志和异常直接展示密钥。
    """

    task_planning_enabled: bool = False

    model_config = SettingsConfigDict(
        env_prefix="MY_AGENT_",
        extra="ignore",
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        del dotenv_settings
        return (
            init_settings,
            env_settings,
            UserSettingsSource(settings_cls),
            file_secret_settings,
        )

    _model_catalog: ModelCatalog = PrivateAttr(default_factory=load_model_catalog)

    provider: str = "demo"
    model: str | None = None
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    deepseek_api_key: SecretStr | None = None
    volcengine_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    compatible_base_url: str | None = None
    compatible_api_key: SecretStr | None = None
    model_image_max_dimension: int = Field(default=2000, ge=1, le=5000)
    model_image_file_reuse: bool = True
    database_url: str = Field(default_factory=system_database_url)
    workspace: Path = Field(default_factory=Path.cwd)
    sandbox_backend: Literal["local", "container", "wsl_bubblewrap"] = "local"
    sandbox_container_image: str = "python:3.13-alpine"
    sandbox_container_runtime: str = "docker"
    sandbox_wsl_distribution: str = "Ubuntu"
    sandbox_wsl_python_environment: str | None = None
    allow_private_network_tools: bool = False
    network_allowed_domains: list[str] = Field(default_factory=list[str])
    web_search_backend: Literal["exa", "searxng", "ddgs_bing"] | None = None
    exa_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("MY_AGENT_EXA_API_KEY", "EXA_API_KEY", "exa_api_key"),
    )
    web_search_endpoint: str | None = None
    browser_executable: str | None = None
    browser_automation_runtime: str | None = None
    mcp_servers: list[McpServerDefinition] = Field(default_factory=list[McpServerDefinition])
    secret_definitions: list[SecretDefinition] = Field(default_factory=list[SecretDefinition])
    max_turns: int = Field(default=200, ge=1, le=200)
    max_total_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens_per_call: int | None = Field(default=None, ge=1)
    model_context_window_tokens: int = Field(default=16_384, ge=4_096)
    model_max_input_tokens: int | None = Field(default=None, ge=1)
    model_context_window_is_input_only: bool = False
    tool_result_capture_max_bytes: int = Field(default=256 * 1024 * 1024, ge=1)
    max_wall_time_seconds: float | None = Field(default=18000, gt=0)
    terminal_synthesis_enabled: bool = False
    max_cost_usd: Decimal | None = Field(default=None, gt=0)
    pricing_version: str | None = None
    input_usd_per_million_tokens: Decimal | None = Field(default=None, ge=0)
    output_usd_per_million_tokens: Decimal | None = Field(default=None, ge=0)
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    task_difficulty: Literal["simple", "standard", "complex"] | None = None
    require_prompt_caching: bool = False
    max_repeated_tool_calls: int = Field(default=3, ge=2, le=20)
    repetition_hints_enabled: bool = True
    repeat_hint_threshold: int = Field(default=3, ge=2, le=20)
    repeat_hint_interval: int = Field(default=3, ge=1, le=20)
    repeat_handoff_after_hints: int = Field(default=2, ge=1, le=20)

    @model_validator(mode="before")
    @classmethod
    def migrate_repetition_threshold(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        value = dict(cast(dict[str, Any], value))
        if "max_repeated_tool_calls" in value:
            old = value["max_repeated_tool_calls"]
            if "repeat_hint_threshold" in value and value["repeat_hint_threshold"] != old:
                raise ValueError("Conflicting repetition threshold configuration.")
            value["repeat_hint_threshold"] = old
        return value

    @model_validator(mode="after")
    def synchronize_repetition_threshold(self) -> Self:
        self.max_repeated_tool_calls = self.repeat_hint_threshold
        return self

    model_routes: list[ModelRoute] = Field(default_factory=list[ModelRoute])
    route_failure_threshold: int = Field(default=2, ge=1, le=20)
    route_cooldown_seconds: float = Field(default=30.0, gt=0, le=3600)
    model_max_attempts: int = Field(default=3, ge=1, le=10)
    model_stream_transactional: bool = False
    model_stream_buffer_max_bytes: int = Field(default=8 * 1024 * 1024, ge=1)
    model_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    model_requests_per_minute: int = Field(default=0, ge=0)
    compaction_enabled: bool = True
    compaction_max_output_tokens: int = Field(default=4_096, ge=1)
    compaction_threshold_tokens: int = Field(default=8_000, ge=100)
    compaction_keep_recent_items: int = Field(default=4, ge=1, le=100)
    context_recovery_index_max_tokens: int = Field(default=2_048, ge=128, le=10_000)
    conversation_history_max_messages: int = Field(default=20, ge=0, le=1_000)
    conversation_summary_segment_messages: int = Field(default=20, ge=1, le=200)
    conversation_summary_max_segments: int = Field(default=20, ge=0, le=100)
    telemetry_service_name: str = "my-agent"
    telemetry_service_version: str = "0.3.0"
    telemetry_environment: str = "local"
    telemetry_sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    telemetry_audit_console_enabled: bool = False
    phoenix_enabled: bool = True
    phoenix_capture_content: bool = False
    phoenix_capture_http: bool = False
    phoenix_port: int = Field(default=6006, ge=1, le=65535)
    # Central local exchange archive, independent of per-evaluation event databases.
    api_capture_directory: Path | None = None
    # Read-only historical benchmark roots; empty uses workspace/workspace when present.
    gaia_record_roots: list[Path] = Field(default_factory=list[Path])
    # 本机单用户可不配置; 一旦配置, 所有 /v1 HTTP 与 WebSocket 都要求 Bearer token.
    # 非 loopback 服务入口另行拒绝匿名启动, 避免无意暴露 Runtime.
    api_bearer_token: SecretStr | None = None
    auto_approve_workspace_writes: bool = True
    project_attachment_max_bytes: int = Field(default=25 * 1024 * 1024, ge=1, le=250 * 1024 * 1024)
    # Optional run-level instructions; the versioned core prompt is packaged separately.
    instructions: str = ""

    @property
    def model_catalog(self) -> ModelCatalog:
        return self._model_catalog

    def capture_secrets(self) -> list[str]:
        """Credentials excluded from local capture and historical exports."""
        return (
            [v.get_secret_value() for v in self.__dict__.values() if isinstance(v, SecretStr)]
            + [item.value.get_secret_value() for item in self.secret_definitions]
            + self.model_catalog.secrets_for(
                {route.provider for route in self.model_routes}
                if self.model_routes
                else {self.provider}
            )
        )

    def with_model(self, provider: str, model: str) -> Self:
        """Validate a model selection while retaining the startup configuration snapshot."""
        selected = self.model_copy(
            update={
                "provider": provider,
                "model": model,
                "model_routes": [],
            }
        )
        return type(self).model_validate(selected)

    def catalog_model(self, provider: str, model: str | None) -> CatalogModel | None:
        if entry := self._model_catalog.providers.get(provider):
            return entry.model_for(model)
        if provider not in BUILTIN_PROVIDERS:
            raise ValueError("Unknown provider; register it in ~/.my-agent/models.json.")
        return None

    @model_validator(mode="after")
    def validate_model_selection(self) -> Self:
        if self.model_routes:
            for route in self.model_routes:
                profile = self.catalog_model(route.provider, route.model)
                if (
                    profile is not None
                    and route.max_output_tokens is not None
                    and route.max_output_tokens > profile.max_output_tokens
                ):
                    raise ValueError("Route output token setting exceeds the model's maxTokens.")
        else:
            profile = self.catalog_model(self.provider, self.model)
            if profile is not None:
                for field in ("max_output_tokens_per_call", "compaction_max_output_tokens"):
                    value = getattr(self, field)
                    if (
                        field in self.model_fields_set
                        and value is not None
                        and value > profile.max_output_tokens
                    ):
                        raise ValueError(
                            "Output token setting exceeds the selected model's maxTokens."
                        )
        return self

    @model_validator(mode="after")
    def resolve_relative_workspace(self) -> Self:
        if self.workspace.is_absolute():
            return self
        object.__setattr__(self, "workspace", (Path.cwd() / self.workspace).resolve())
        return self

    @model_validator(mode="after")
    def validate_cost_configuration(self) -> Self:
        pricing_fields = (
            self.pricing_version,
            self.input_usd_per_million_tokens,
            self.output_usd_per_million_tokens,
        )
        if any(value is not None for value in pricing_fields) and not all(
            value is not None for value in pricing_fields
        ):
            raise ValueError("Pricing requires version and both token rates.")
        if self.max_cost_usd is not None:
            if not all(value is not None for value in pricing_fields):
                raise ValueError("max_cost_usd requires versioned pricing.")
            if self.max_output_tokens_per_call is None:
                raise ValueError("max_cost_usd requires max_output_tokens_per_call.")
        if self.provider == "compatible" and self.provider not in self._model_catalog.providers:
            if self.compatible_base_url is None or self.model is None:
                raise ValueError("compatible provider requires compatible_base_url and model.")
            parsed = urlsplit(self.compatible_base_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("compatible_base_url must be an absolute HTTP(S) URL.")
            if parsed.username is not None or parsed.password is not None:
                raise ValueError("compatible_base_url must not contain credentials.")
        if self.web_search_endpoint is not None:
            search = urlsplit(self.web_search_endpoint)
            if search.scheme not in {"http", "https"} or not search.netloc:
                raise ValueError("web_search_endpoint must be an absolute HTTP(S) URL.")
            if search.username is not None or search.password is not None:
                raise ValueError("web_search_endpoint must not contain credentials.")
        if self.web_search_backend == "searxng" and self.web_search_endpoint is None:
            raise ValueError("searxng web_search_backend requires web_search_endpoint.")
        if self.exa_api_key is not None and not self.exa_api_key.get_secret_value().strip():
            raise ValueError("exa_api_key must not be empty.")
        if self.web_search_backend == "exa" and self.exa_api_key is None:
            raise ValueError("exa web_search_backend requires exa_api_key.")
        return self

    @property
    def resolved_web_search_backend(self) -> Literal["exa", "searxng", "ddgs_bing"] | None:
        if self.web_search_backend is not None:
            return self.web_search_backend
        if self.web_search_endpoint is not None:
            return "searxng"
        if self.exa_api_key is not None:
            return "exa"
        return None

    @property
    def image_token_budgets_by_provider(self) -> dict[str, dict[str, int]]:
        """Derived from model attributes; not a second user-configured mapping."""
        return {
            name: {model.id: model.image_tokens for model in entry.models}
            for name, entry in self._model_catalog.providers.items()
        }

    @property
    def resolved_image_token_budgets(self) -> dict[str, int]:
        configured = self.image_token_budgets_by_provider
        if not self.model_routes:
            return dict(configured.get(self.provider, {}))
        # Before selection, do not assume that auto/fallback chooses the cheapest image budget.
        budgets: dict[str, int] = {}
        for route in self.model_routes:
            value = configured.get(route.provider, {}).get(route.model, 8192)
            for key in (route.model, route.route_id, "auto"):
                budgets[key] = max(budgets.get(key, 0), value)
        return budgets

    @property
    def resolved_model(self) -> str:
        """显式 model 优先, 否则按 Provider 选择项目默认模型."""

        if self.model_routes:
            return "auto"
        if self.model:
            return self.model
        if entry := self._model_catalog.providers.get(self.provider):
            return entry.models[0].id
        if self.provider == "deepseek":
            return DEEPSEEK_DEFAULT_MODEL
        if self.provider == "volcengine":
            return VOLCENGINE_DEFAULT_MODEL
        if self.provider == "anthropic":
            return ANTHROPIC_DEFAULT_MODEL
        return "gpt-5-mini"
