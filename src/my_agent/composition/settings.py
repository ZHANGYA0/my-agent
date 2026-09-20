"""应用配置及 Provider 默认值解析."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from my_agent.domain.models import ModelRoute
from my_agent.models.providers.anthropic import ANTHROPIC_DEFAULT_MODEL
from my_agent.models.providers.deepseek import DEEPSEEK_DEFAULT_MODEL
from my_agent.tools.external_protocol import McpServerDefinition
from my_agent.tools.secrets import SecretDefinition


class Settings(BaseSettings):
    """从环境变量和被 Git 忽略的 `.env` 读取配置.

    `SecretStr` 防止日志和异常输出直接展示 DeepSeek API Key. 密钥仍不应进入事件 payload.
    """

    model_config = SettingsConfigDict(
        env_prefix="MY_AGENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    provider: Literal["demo", "openai", "deepseek", "anthropic", "compatible"] = "demo"
    model: str | None = None
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    deepseek_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    compatible_base_url: str | None = None
    compatible_api_key: SecretStr | None = None
    database_url: str = "sqlite+aiosqlite:///./my-agent.db"
    workspace: Path = Field(default_factory=Path.cwd)
    sandbox_backend: Literal["local", "container"] = "local"
    sandbox_container_image: str = "python:3.13-alpine"
    sandbox_container_runtime: str = "docker"
    allow_private_network_tools: bool = False
    network_allowed_domains: list[str] = Field(default_factory=list[str])
    web_search_endpoint: str | None = None
    browser_executable: str | None = None
    browser_automation_runtime: str | None = None
    mcp_servers: list[McpServerDefinition] = Field(default_factory=list[McpServerDefinition])
    secret_definitions: list[SecretDefinition] = Field(default_factory=list[SecretDefinition])
    max_turns: int = Field(default=12, ge=1, le=100)
    max_total_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens_per_call: int | None = Field(default=None, ge=1)
    max_wall_time_seconds: float | None = Field(default=None, gt=0)
    max_cost_usd: Decimal | None = Field(default=None, gt=0)
    pricing_version: str | None = None
    input_usd_per_million_tokens: Decimal | None = Field(default=None, ge=0)
    output_usd_per_million_tokens: Decimal | None = Field(default=None, ge=0)
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    task_difficulty: Literal["simple", "standard", "complex"] | None = None
    require_prompt_caching: bool = False
    max_repeated_tool_calls: int = Field(default=3, ge=2, le=20)
    model_routes: list[ModelRoute] = Field(default_factory=list[ModelRoute])
    route_failure_threshold: int = Field(default=2, ge=1, le=20)
    route_cooldown_seconds: float = Field(default=30.0, gt=0, le=3600)
    model_max_attempts: int = Field(default=3, ge=1, le=10)
    model_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    model_requests_per_minute: int = Field(default=0, ge=0)
    compaction_enabled: bool = True
    compaction_threshold_tokens: int = Field(default=8_000, ge=100)
    compaction_keep_recent_items: int = Field(default=4, ge=1, le=100)
    conversation_history_max_messages: int = Field(default=20, ge=0, le=1_000)
    conversation_summary_segment_messages: int = Field(default=20, ge=1, le=200)
    conversation_summary_max_segments: int = Field(default=20, ge=0, le=100)
    telemetry_enabled: bool = False
    telemetry_service_name: str = "my-agent"
    telemetry_service_version: str = "0.3.0"
    telemetry_environment: str = "local"
    telemetry_sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    telemetry_otlp_endpoint: str | None = None
    telemetry_otlp_headers: SecretStr | None = None
    telemetry_export_interval_seconds: int = Field(default=10, ge=1, le=300)
    telemetry_audit_console_enabled: bool = False
    # 本机单用户可不配置; 一旦配置, 所有 /v1 HTTP 与 WebSocket 都要求 Bearer token.
    # 非 loopback 服务入口另行拒绝匿名启动, 避免无意暴露 Runtime.
    api_bearer_token: SecretStr | None = None
    auto_approve_workspace_writes: bool = True
    project_attachment_max_bytes: int = Field(default=25 * 1024 * 1024, ge=1, le=250 * 1024 * 1024)
    instructions: str = (
        "You are a careful local Agent. Use tools when needed, respect the workspace boundary, "
        "and explain the completed outcome clearly."
    )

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
        if self.provider == "compatible":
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
        return self

    @property
    def resolved_model(self) -> str:
        """显式 model 优先, 否则按 Provider 选择项目默认模型."""

        if self.model_routes:
            return "auto"
        if self.model:
            return self.model
        if self.provider == "deepseek":
            return DEEPSEEK_DEFAULT_MODEL
        if self.provider == "anthropic":
            return ANTHROPIC_DEFAULT_MODEL
        return "gpt-5-mini"
