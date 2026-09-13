"""显式模型目录、确定性成本选择和受控 Provider fallback。"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast

from my_agent.domain.models import (
    ModelCapabilities,
    ModelRequest,
    ModelResponse,
    ModelRoute,
    ModelRouteSignal,
    ModelStreamEvent,
)
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.models.gateway import classify_provider_error
from my_agent.models.protocol import (
    ModelProvider,
    StreamingModelProvider,
)

_DIFFICULTY = {"simple": 0, "standard": 1, "complex": 2}


@dataclass(frozen=True, slots=True)
class RouteCandidate:
    route: ModelRoute
    provider: ModelProvider


@dataclass(frozen=True, slots=True)
class RouterOptions:
    failure_threshold: int = 2
    cooldown_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.failure_threshold < 1:
            raise ValueError("failure_threshold must be positive.")
        if self.cooldown_seconds <= 0:
            raise ValueError("cooldown_seconds must be positive.")


@dataclass(slots=True)
class _Health:
    failures: int = 0
    unhealthy_until: float = 0.0


class RoutedModelProvider:
    """按显式目录选择候选; 只在未交付正文且错误可重试时 fallback。"""

    name = "router"

    def __init__(
        self,
        candidates: list[RouteCandidate],
        options: RouterOptions | None = None,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not candidates:
            raise ValueError("At least one model route is required.")
        route_ids = [candidate.route.route_id for candidate in candidates]
        if len(set(route_ids)) != len(route_ids):
            raise ValueError("Model route ids must be unique.")
        self._candidates = candidates
        self._options = options or RouterOptions()
        self._monotonic = monotonic
        self._health = {route_id: _Health() for route_id in route_ids}

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            streaming=any(candidate.route.capabilities.streaming for candidate in self._candidates),
            tool_calling=any(
                candidate.route.capabilities.tool_calling for candidate in self._candidates
            ),
            reasoning_effort=any(
                candidate.route.capabilities.reasoning_effort for candidate in self._candidates
            ),
            prompt_caching=any(
                candidate.route.capabilities.prompt_caching for candidate in self._candidates
            ),
        )

    async def generate(self, request: ModelRequest) -> ModelResponse:
        candidates = self._eligible_candidates(request)
        last_error: ModelProviderError | None = None
        for index, candidate in enumerate(candidates):
            try:
                response = await candidate.provider.generate(
                    request.model_copy(update={"model": candidate.route.model})
                )
            except Exception as error:
                classified = classify_provider_error(error, attempts=1)
                self._record_failure(candidate.route.route_id, classified)
                last_error = classified
                if not classified.retryable or index == len(candidates) - 1:
                    raise classified from error
                continue
            self._record_success(candidate.route.route_id)
            return self._with_routing_metadata(response, candidate.route, index)
        assert last_error is not None
        raise last_error

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        candidates = self._eligible_candidates(request)
        selected = candidates[0]
        yield ModelStreamEvent.routed(self._signal(selected.route, request, reason="selected"))
        for index, candidate in enumerate(candidates):
            emitted_content = False
            routed_request = request.model_copy(update={"model": candidate.route.model})
            try:
                if isinstance(candidate.provider, StreamingModelProvider):
                    provider_stream = candidate.provider.stream(routed_request)
                    async with aclosing(
                        cast(AsyncGenerator[ModelStreamEvent, None], provider_stream)
                    ) as stream:
                        async for event in stream:
                            if event.type == "text_delta" and event.delta:
                                emitted_content = True
                            if event.type == "completed" and event.response is not None:
                                event = ModelStreamEvent.completed(
                                    self._with_routing_metadata(
                                        event.response, candidate.route, index
                                    )
                                )
                            yield event
                else:
                    response = await candidate.provider.generate(routed_request)
                    if response.final_text:
                        emitted_content = True
                        yield ModelStreamEvent.text_delta(response.final_text)
                    yield ModelStreamEvent.completed(
                        self._with_routing_metadata(response, candidate.route, index)
                    )
            except Exception as error:
                classified = classify_provider_error(error, attempts=1)
                self._record_failure(candidate.route.route_id, classified)
                if emitted_content or not classified.retryable or index == len(candidates) - 1:
                    raise classified from error
                fallback = candidates[index + 1]
                yield ModelStreamEvent.routed(
                    self._signal(
                        fallback.route,
                        request,
                        reason="fallback",
                        fallback_from_route_id=candidate.route.route_id,
                        failure_category=classified.kind.value,
                    )
                )
                continue
            self._record_success(candidate.route.route_id)
            return

    def _eligible_candidates(self, request: ModelRequest) -> list[RouteCandidate]:
        now = self._monotonic()
        eligible: list[tuple[Decimal | None, RouteCandidate]] = []
        for candidate in self._candidates:
            route = candidate.route
            if request.model != "auto" and request.model not in {route.model, route.route_id}:
                continue
            if _DIFFICULTY[route.max_task_difficulty] < _DIFFICULTY[request.task_difficulty]:
                continue
            if request.reasoning_effort is not None and not route.capabilities.reasoning_effort:
                continue
            if request.require_prompt_caching and not route.capabilities.prompt_caching:
                continue
            health = self._health[route.route_id]
            if health.unhealthy_until > now:
                continue
            estimated_cost = self._estimated_cost(route, request)
            if request.remaining_cost_usd is not None:
                if estimated_cost is None or estimated_cost > request.remaining_cost_usd:
                    continue
            eligible.append((estimated_cost, candidate))
        if not eligible:
            raise ModelProviderError(
                "No healthy model route satisfies capability, difficulty, model, and budget.",
                kind=ProviderErrorKind.INVALID_REQUEST,
                retryable=False,
                attempts=0,
            )
        eligible.sort(
            key=lambda item: (
                item[0] is None,
                item[0] or Decimal(0),
                item[1].route.priority,
                item[1].route.route_id,
            )
        )
        return [candidate for _, candidate in eligible]

    @staticmethod
    def _estimated_cost(route: ModelRoute, request: ModelRequest) -> Decimal | None:
        if (
            route.pricing is None
            or request.estimated_input_tokens is None
            or request.max_output_tokens is None
        ):
            return None
        million = Decimal(1_000_000)
        return (
            Decimal(request.estimated_input_tokens) * route.pricing.input_usd_per_million_tokens
            + Decimal(request.max_output_tokens) * route.pricing.output_usd_per_million_tokens
        ) / million

    def _signal(
        self,
        route: ModelRoute,
        request: ModelRequest,
        *,
        reason: Literal["selected", "fallback"],
        fallback_from_route_id: str | None = None,
        failure_category: str | None = None,
    ) -> ModelRouteSignal:
        return ModelRouteSignal(
            route=route,
            reason=reason,
            estimated_cost_usd=self._estimated_cost(route, request),
            fallback_from_route_id=fallback_from_route_id,
            failure_category=failure_category,
        )

    def _record_failure(self, route_id: str, error: ModelProviderError) -> None:
        if not error.retryable:
            return
        health = self._health[route_id]
        health.failures += 1
        if health.failures >= self._options.failure_threshold:
            health.unhealthy_until = self._monotonic() + self._options.cooldown_seconds

    def _record_success(self, route_id: str) -> None:
        self._health[route_id] = _Health()

    @staticmethod
    def _with_routing_metadata(
        response: ModelResponse, route: ModelRoute, fallback_count: int
    ) -> ModelResponse:
        metadata = dict(response.provider_metadata)
        metadata["routing"] = {
            "route_id": route.route_id,
            "catalog_version": route.catalog_version,
            "provider": route.provider,
            "model": route.model,
            "fallback_count": fallback_count,
            "pricing_version": route.pricing.version if route.pricing else None,
        }
        return response.model_copy(update={"provider_metadata": metadata})
