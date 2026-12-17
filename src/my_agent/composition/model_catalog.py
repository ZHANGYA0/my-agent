"""User-owned model definitions, independent of runtime settings and adapters."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator

from my_agent.composition.user_config import models_file

BUILTIN_PROVIDERS = frozenset(
    {
        "demo",
        "openai",
        "deepseek",
        "volcengine",
        "anthropic",
        "compatible",
    }
)


class CatalogModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, hide_input_in_errors=True)

    id: str = Field(min_length=1)
    api_model: str | None = Field(default=None, alias="apiModel", min_length=1)
    name: str | None = None
    context_window_tokens: int = Field(default=16_384, alias="contextWindow", ge=4_096)
    max_output_tokens: int = Field(default=4_096, alias="maxTokens", ge=1)
    image_tokens: int = Field(default=8_192, alias="imageTokens", strict=True, ge=1)
    input: list[Literal["text", "image"]] = Field(default_factory=lambda: ["text"], min_length=1)

    @model_validator(mode="after")
    def validate_limits(self) -> Self:
        if not self.id.strip():
            raise ValueError("Model id must not be blank.")
        if self.max_output_tokens > self.context_window_tokens:
            raise ValueError("maxTokens must not exceed contextWindow.")
        if "text" not in self.input:
            raise ValueError("Chat models must accept text input.")
        return self

    @property
    def default_output_tokens(self) -> int:
        # The field default is the fallback; an explicit model limit must be honored.
        return self.max_output_tokens

    @property
    def summary_output_tokens(self) -> int:
        return min(4_096, self.max_output_tokens)

    @property
    def default_timeout_seconds(self) -> float:
        return 120.0

    @property
    def supports_image_input(self) -> bool:
        return "image" in self.input


class CatalogProvider(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, hide_input_in_errors=True)

    api: Literal["openai-completions", "openai-responses"]
    base_url: str = Field(alias="baseUrl", min_length=1)
    api_key: SecretStr | None = Field(default=None, alias="apiKey")
    models: list[CatalogModel] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_provider(self) -> Self:
        try:
            parsed = urlsplit(self.base_url)
            valid = (
                parsed.scheme in {"http", "https"}
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and not parsed.query
                and not parsed.fragment
            )
            _ = parsed.port
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(
                "baseUrl must be an absolute HTTP(S) URL without credentials, query or fragment."
            )
        ids = [model.id for model in self.models]
        if len(ids) != len(set(ids)):
            raise ValueError("Model ids must be unique within each provider.")
        return self

    def model_for(self, model_id: str | None) -> CatalogModel:
        if model_id is None:
            return self.models[0]
        for model in self.models:
            if model.id == model_id:
                return model
        raise ValueError("Selected model is not registered on this provider in models.json.")

    def resolve_api_key(self) -> str | None:
        if self.api_key is None:
            return None
        value = self.api_key.get_secret_value()
        match = re.fullmatch(
            r"\$(?:([A-Za-z_][A-Za-z0-9_]*)|\{([A-Za-z_][A-Za-z0-9_]*)\})",
            value,
        )
        if match:
            name = match.group(1) or match.group(2)
            resolved = os.environ.get(name)
            if not resolved or not resolved.strip():
                raise ValueError(f"models.json apiKey requires environment variable {name}.")
            return resolved
        if value.startswith(("!", "$", "<")) or not value.strip():
            raise ValueError(
                "apiKey must be a literal key or a $NAME / ${NAME} environment reference."
            )
        return value


class ModelCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    providers: dict[str, CatalogProvider] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_names(self) -> Self:
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) for name in self.providers):
            raise ValueError(
                "Provider names must use letters, digits, dots, underscores or hyphens."
            )
        return self

    def secrets_for(self, selected: set[str]) -> list[str]:
        """Resolve selected credentials before creating runtime resources."""
        secrets: list[str] = []
        for name, entry in self.providers.items():
            if name in selected:
                if key := entry.resolve_api_key():
                    secrets.append(key)
            elif entry.api_key is not None:
                key = entry.api_key.get_secret_value()
                if key and not key.startswith("$"):
                    secrets.append(key)
        return secrets


def load_model_catalog(path: Path | None = None) -> ModelCatalog:
    source = path or models_file()
    try:
        content = source.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ModelCatalog()
    except (OSError, UnicodeError):
        raise ValueError(f"Cannot read model configuration: {source}.") from None
    try:
        return ModelCatalog.model_validate_json(content)
    except ValidationError as error:
        # Pydantic's default diagnostics can echo entire objects containing API keys.
        problems = [
            f"{'.'.join(str(part) for part in item['loc']) or 'root'}: {item['msg']}"
            for item in error.errors(include_input=False, include_context=False)
        ]
        raise ValueError(f"Invalid models.json at {source}; {'; '.join(problems)}.") from None
