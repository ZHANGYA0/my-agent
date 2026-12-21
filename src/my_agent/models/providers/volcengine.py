"""Volcengine Ark Agent Plan Responses API adapter and model catalog."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import TYPE_CHECKING, Any, cast

from my_agent.context.media import ContextMediaLimits
from my_agent.domain.models import ModelProviderCapabilities, ModelRequest, ModelStreamEvent
from my_agent.models.defaults import (
    VOLCENGINE_AGENT_PLAN_BASE_URL as VOLCENGINE_AGENT_PLAN_BASE_URL,
)
from my_agent.models.defaults import VOLCENGINE_DEFAULT_MODEL as VOLCENGINE_DEFAULT_MODEL
from my_agent.models.errors import (
    ModelProviderError,
    ModelResponseIncompleteError,
    ProviderErrorKind,
)
from my_agent.models.image_preparation import DEFAULT_IMAGE_MAX_DIMENSION
from my_agent.models.lazy_client import LazyClient
from my_agent.models.profiles import (
    VolcengineModelProfile as VolcengineModelProfile,
)
from my_agent.models.profiles import (
    volcengine_model_profile as volcengine_model_profile,
)
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.models.stream_activity import record_response_frame
from my_agent.observability.api_capture import ApiCaptureStore
from my_agent.observability.http_capture import capture_async_client

if TYPE_CHECKING:
    from arkruntime import AsyncArk  # pyright: ignore[reportMissingTypeStubs]
    from openai import AsyncOpenAI

_STREAM_CLOSE_GRACE_SECONDS = 0.25


class VolcengineResponsesProvider(OpenAIResponsesProvider):
    """Use the official Ark SDK on the Agent Plan subscription endpoint."""

    def __init__(
        self,
        api_key: str,
        *,
        client: AsyncArk | AsyncOpenAI | None = None,
        api_capture: ApiCaptureStore | None = None,
        image_max_dimension: int = DEFAULT_IMAGE_MAX_DIMENSION,
    ) -> None:
        def create_client() -> AsyncArk:
            from arkruntime import AsyncArk  # pyright: ignore[reportMissingTypeStubs]

            return AsyncArk(
                api_key=api_key,
                base_url=VOLCENGINE_AGENT_PLAN_BASE_URL,
                http_client=(
                    capture_async_client(
                        api_capture, provider="volcengine", timeout=600, follow_redirects=True
                    )
                    if api_capture is not None
                    else None
                ),
            )

        resolved_client = client if client is not None else LazyClient(create_client)
        # Both SDKs expose the Responses create contract. Keep request conversion
        # and normalization shared while isolating the wire client to this provider.
        super().__init__(
            cast("AsyncOpenAI", resolved_client),
            provider_name="volcengine",
            image_max_dimension=image_max_dimension,
        )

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
                kind=ProviderErrorKind.CONTEXT_WINDOW,
                retryable=False,
                attempts=0,
            )
        return arguments

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        # Ark's raw event iterator tolerates Agent Plan's initial null function
        # arguments; the OpenAI SDK's higher-level stream accumulator does not.
        client = cast(Any, self._client)
        arguments = await self._prepare_request_arguments(request)
        stream: Any = await client.responses.create(**arguments, stream=True)
        completed: Any | None = None
        reasoning_text: list[str] = []
        reasoning_summary: list[str] = []
        text_parts: list[str] = []
        try:
            async for event in stream:
                event_type = getattr(event, "type", None)
                delta = getattr(event, "delta", None)
                record_response_frame(event_type, delta)
                if event_type == "response.incomplete":
                    details = getattr(event.response, "incomplete_details", None)
                    reason = getattr(details, "reason", None) or "unknown reason"
                    if reason != "max_output_tokens":
                        raise ModelResponseIncompleteError(str(reason))
                    completed = event.response
                    break
                if event_type == "response.failed":
                    error = getattr(event.response, "error", None)
                    message = getattr(error, "message", None) or "unknown provider error"
                    raise RuntimeError(f"Model response failed: {message}")
                if event_type == "response.completed":
                    completed = event.response
                    continue
                if not isinstance(delta, str) or not delta:
                    continue
                if event_type in {
                    "response.reasoning_text.delta",
                    "response.reasoning_summary_text.delta",
                }:
                    target = (
                        reasoning_text
                        if event_type == "response.reasoning_text.delta"
                        else reasoning_summary
                    )
                    target.append(delta)
                    yield ModelStreamEvent.reasoning_delta(delta)
                elif event_type == "response.output_text.delta":
                    text_parts.append(delta)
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
                done, _ = await asyncio.wait({close_task}, timeout=_STREAM_CLOSE_GRACE_SECONDS)
                if close_task in done:
                    close_task.result()
                else:
                    close_task.cancel()
                    close_task.add_done_callback(_consume_background_task)
        if completed is None:
            raise RuntimeError("Model stream ended without response.completed")
        response = self._normalize(completed)
        if not response.final_text and text_parts:
            response = response.model_copy(update={"final_text": "".join(text_parts)})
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
