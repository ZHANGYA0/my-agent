"""Volcengine Ark Agent Plan Responses API adapter and model catalog."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, cast

from arkruntime import AsyncArk  # pyright: ignore[reportMissingTypeStubs]
from openai import AsyncOpenAI

from my_agent.context.media import ContextMediaLimits
from my_agent.domain.models import ModelProviderCapabilities, ModelRequest, ModelStreamEvent
from my_agent.models.errors import (
    ModelProviderError,
    ModelResponseIncompleteError,
    ProviderErrorKind,
)
from my_agent.models.providers.openai import OpenAIResponsesProvider

VOLCENGINE_AGENT_PLAN_BASE_URL = "https://ark.cn-beijing.volces.com/api/plan/v3"
VOLCENGINE_DEFAULT_MODEL = "deepseek-v4.1-flash"
_STREAM_CLOSE_GRACE_SECONDS = 0.25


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
        1_024_000, 65_536, 65_536, 120.0,
        supports_image_input=True, terminal_json_output=True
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


class VolcengineResponsesProvider(OpenAIResponsesProvider):
    """Use the official Ark SDK on the Agent Plan subscription endpoint."""

    def __init__(self, api_key: str, *, client: AsyncArk | AsyncOpenAI | None = None) -> None:
        resolved_client = client or AsyncArk(
            api_key=api_key,
            base_url=VOLCENGINE_AGENT_PLAN_BASE_URL,
        )
        # Both SDKs expose the Responses create contract. Keep request conversion
        # and normalization shared while isolating the wire client to this provider.
        super().__init__(cast(AsyncOpenAI, resolved_client), provider_name="volcengine")

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(
            streaming=True,
            tool_calling=True,
            reasoning_effort=True,
        )

    def context_media_limits(self, request: ModelRequest) -> ContextMediaLimits:
        # Ark image-understanding docs: base64 requests must stay below 64 MB.
        # No verified universal image-count cap: do not invent a rolling count.
        # https://docs.volcengine.com/docs/ark/image-understanding?lang=zh
        return ContextMediaLimits(max_request_bytes=64_000_000)

    def _request_arguments(self, request: ModelRequest) -> dict[str, object]:
        arguments = super()._request_arguments(request)
        # Last guard on materialized base64, in case metadata estimation was stale.
        if len(json.dumps(arguments, ensure_ascii=True).encode("utf-8")) >= 64_000_000:
            raise ModelProviderError(
                "Ark request body exceeds the 64 MB limit.",
                kind=ProviderErrorKind.CONTEXT_WINDOW, retryable=False, attempts=0,
            )
        return arguments

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        # Ark's raw event iterator tolerates Agent Plan's initial null function
        # arguments; the OpenAI SDK's higher-level stream accumulator does not.
        client = cast(Any, self._client)
        stream: Any = await client.responses.create(**self._request_arguments(request), stream=True)
        completed: Any | None = None
        reasoning_text: list[str] = []
        reasoning_summary: list[str] = []
        try:
            async for event in stream:
                event_type = getattr(event, "type", None)
                if event_type == "response.incomplete":
                    details = getattr(event.response, "incomplete_details", None)
                    reason = getattr(details, "reason", None) or "unknown reason"
                    raise ModelResponseIncompleteError(str(reason))
                if event_type == "response.failed":
                    error = getattr(event.response, "error", None)
                    message = getattr(error, "message", None) or "unknown provider error"
                    raise RuntimeError(f"Model response failed: {message}")
                if event_type == "response.completed":
                    completed = event.response
                    continue
                delta = getattr(event, "delta", None)
                if not isinstance(delta, str) or not delta:
                    continue
                if event_type in {
                    "response.reasoning_text.delta",
                    "response.reasoning_summary_text.delta",
                }:
                    target = (
                        reasoning_text if event_type == "response.reasoning_text.delta"
                        else reasoning_summary
                    )
                    target.append(delta)
                    yield ModelStreamEvent.reasoning_delta(delta)
                elif event_type == "response.output_text.delta":
                    yield ModelStreamEvent.text_delta(delta)
        finally:
            # Ark's stream context manager awaits response cleanup without a bound. In a
            # long reasoning stream that can delay asyncio cancellation far beyond the
            # persisted run deadline. Bound only cleanup here: the Runtime/Gateway owns
            # the actual generation deadline and has already cancelled the read.
            raw_close = getattr(stream, "close", None)
            if callable(raw_close):
                close = cast(Callable[[], Coroutine[Any, Any, None]], raw_close)
                close_task: asyncio.Task[None] = asyncio.create_task(close())
                done, _ = await asyncio.wait(
                    {close_task}, timeout=_STREAM_CLOSE_GRACE_SECONDS
                )
                if close_task in done:
                    close_task.result()
                else:
                    close_task.cancel()
                    close_task.add_done_callback(_consume_background_task)
        if completed is None:
            raise RuntimeError("Model stream ended without response.completed")
        response = self._normalize(completed)
        # Some compatible streams deliver text only through deltas. Preserve
        # that received text in the durable completed response, not just the UI
        # log. Prefer the final object; never merge full text and its summary.
        if not response.reasoning:
            recorded = "".join(reasoning_text or reasoning_summary)
            if recorded:
                response = response.model_copy(update={"reasoning": recorded})
        yield ModelStreamEvent.completed(response)


def _consume_background_task(task: asyncio.Task[Any]) -> None:
    """Consume a detached cleanup task's outcome without blocking cancellation."""

    if task.cancelled():
        return
    try:
        task.exception()
    except asyncio.CancelledError:
        return
