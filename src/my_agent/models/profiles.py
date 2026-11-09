"""Verified model limits, independent of provider SDK implementations."""

from __future__ import annotations

from dataclasses import dataclass

from my_agent.models.defaults import DEEPSEEK_V41_FLASH_ALIAS


@dataclass(frozen=True, slots=True)
class DeepSeekModelProfile:
    context_window_tokens: int
    max_output_tokens: int
    default_output_tokens: int
    default_timeout_seconds: float
    supports_image_input: bool = False

    @property
    def summary_output_tokens(self) -> int:
        """Initial summary cap; output-limit retries may use the full call cap."""

        return max(4_096, self.default_output_tokens // 4)


# The window and maximum are provider-reported. Responses does not publish a
# default output cap; use the provider's 64K thinking-mode Chat default as this
# application's explicit Responses per-call cap.
_V4_PROFILE = DeepSeekModelProfile(
    context_window_tokens=1_048_576,
    max_output_tokens=393_216,
    default_output_tokens=65_536,
    default_timeout_seconds=120.0,
    supports_image_input=True,
)


def deepseek_model_profile(model: str) -> DeepSeekModelProfile | None:
    """Return known model limits; unknown model names retain generic settings."""

    if model in {
        "deepseek-v4-pro",
        "deepseek-flash",
        DEEPSEEK_V41_FLASH_ALIAS,
        "deepseek-v4-flash",
        "deepseek-v4-flash-vision-exp",
    }:
        return _V4_PROFILE
    return None


@dataclass(frozen=True, slots=True)
class VolcengineModelProfile:
    context_window_tokens: int
    max_output_tokens: int
    default_output_tokens: int
    default_timeout_seconds: float
    supports_image_input: bool = False
    terminal_json_output: bool = False

    @property
    def summary_output_tokens(self) -> int:
        return max(4_096, self.default_output_tokens // 4)


# These are Agent Plan model names, not the versioned pay-as-you-go Ark model IDs.
# Limits use the conservative Agent Plan/OpenCode catalog rather than the larger
# base-model theoretical output cap. New models need a verified profile entry.
_MODEL_PROFILES: dict[str, VolcengineModelProfile] = {
    # Agent Plan's official ZCode catalog (verified 2026-10-10):
    # https://docs.volcengine.com/docs/ark/agent-plan-personal-zcode?lang=zh
    "kimi-k3": VolcengineModelProfile(
        1_024_000, 131_072, 131_072, 120.0, supports_image_input=True
    ),
    "ark-code-latest": VolcengineModelProfile(256_000, 32_000, 32_000, 120.0),
    "deepseek-v4.1-flash": VolcengineModelProfile(
        1_024_000, 65_536, 65_536, 120.0, supports_image_input=True, terminal_json_output=True
    ),
    "deepseek-v4-flash": VolcengineModelProfile(1_024_000, 65_536, 65_536, 120.0),
    "deepseek-v4-pro": VolcengineModelProfile(1_024_000, 65_536, 65_536, 120.0),
    "doubao-seed-2.1-lite": VolcengineModelProfile(
        1_024_000, 65_536, 65_536, 120.0, supports_image_input=True
    ),
    "doubao-seed-2.1-pro": VolcengineModelProfile(
        1_024_000, 65_536, 65_536, 120.0, supports_image_input=True
    ),
}


def volcengine_model_profile(model: str) -> VolcengineModelProfile | None:
    """Return verified Agent Plan limits; unknown names keep generic settings."""

    return _MODEL_PROFILES.get(model)
