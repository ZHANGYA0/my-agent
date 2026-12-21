"""在显式模型目录中确定性选路, 并在安全条件下受控降级。

组合根为每条 ModelRoute 创建一个候选 Provider。本类根据请求模型、任务难度、能力要求、
剩余预算、候选健康状态和预计成本筛选排序, 并通过 ``route_selected / route_fallback``
流事件把决策依据交给 Runtime 持久化。
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast

from my_agent.context.budget import ContextBudget
from my_agent.context.media import ContextMediaLimits, image_references
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.domain.models import (
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelRoute,
    ModelRoutingDecision,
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
    """按显式目录选择候选, 只在未交付正文且错误可重试时 fallback。

    路由器自身不做同一 Provider 的网络重试, 那是每个候选外层 ModelGateway 的职责。
    它只决定“当前候选最终失败后是否换下一个候选”, 并维护一个简单熔断健康状态。
    """

    name = "router"

    def __init__(
        self,
        candidates: list[RouteCandidate],
        options: RouterOptions | None = None,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        default_context_window_tokens: int = 16_384,
        image_token_budgets: dict[str, dict[str, int]] | None = None,
        default_max_input_tokens: int | None = None,
        default_context_window_is_input_only: bool = False,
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
        self._default_context_window_tokens = default_context_window_tokens
        self._default_max_input_tokens = default_max_input_tokens
        self._default_context_window_is_input_only = default_context_window_is_input_only
        self._token_estimator = HeuristicTokenEstimator()
        self._image_token_budgets = image_token_budgets or {}

    def _estimate_route_input(self, route: ModelRoute, request: ModelRequest) -> int:
        if self._image_token_budgets and any(image_references(item) for item in request.items):
            estimator = HeuristicTokenEstimator(
                image_token_budgets=self._image_token_budgets.get(route.provider, {}),
            )
            return estimator.estimate_request(request.model_copy(update={"model": route.model}))
        return request.estimated_input_tokens or self._token_estimator.estimate_request(request)

    def context_budget(self, request: ModelRequest) -> ContextBudget:
        """Budget for the route currently selected by the same eligibility order."""

        route = self._eligible_candidates(request)[0].route
        return self._route_budget(route, request)

    def context_route_key(self, request: ModelRequest) -> str:
        route = self._eligible_candidates(request)[0].route
        return route.route_id

    def context_media_limits(self, request: ModelRequest) -> ContextMediaLimits:
        candidate = self._eligible_candidates(request)[0]
        limits_for = getattr(candidate.provider, "context_media_limits", None)
        if callable(limits_for):
            return cast(Callable[[ModelRequest], ContextMediaLimits], limits_for)(
                request.model_copy(update={"model": candidate.route.model})
            )
        return ContextMediaLimits()

    def _route_budget(self, route: ModelRoute, request: ModelRequest) -> ContextBudget:
        input_limits = [
            value
            for value in (route.max_input_tokens, self._default_max_input_tokens)
            if value is not None
        ]
        output = request.max_output_tokens or 4_096
        if route.max_output_tokens is not None:
            output = min(output, route.max_output_tokens)
        return ContextBudget(
            context_window_tokens=(
                route.context_window_tokens or self._default_context_window_tokens
            ),
            max_output_tokens=output,
            max_input_tokens=min(input_limits) if input_limits else None,
            context_window_is_input_only=(
                route.context_window_is_input_only
                if route.context_window_tokens is not None
                else self._default_context_window_is_input_only
            ),
        )

    def _check_capacity(self, route: ModelRoute, request: ModelRequest) -> ModelRequest:
        routed = request.model_copy(update={"model": route.model})
        output = self._route_budget(route, request).max_output_tokens
        routed = routed.model_copy(update={"max_output_tokens": output})
        candidate = next(value for value in self._candidates if value.route == route)
        limits_for = getattr(candidate.provider, "context_media_limits", None)
        if callable(limits_for):
            limits = cast(Callable[[ModelRequest], ContextMediaLimits], limits_for)(routed)
            if not limits.fits(routed):
                raise ModelProviderError(
                    f"Route {route.route_id} image/request-size limit exceeded.",
                    kind=ProviderErrorKind.CONTEXT_WINDOW,
                    retryable=False,
                    attempts=0,
                )
        estimated = self._estimate_route_input(route, routed)
        if estimated > self._route_budget(route, routed).input_budget:
            raise ModelProviderError(
                f"Route {route.route_id} input exceeds its context budget.",
                kind=ProviderErrorKind.CONTEXT_WINDOW,
                retryable=False,
                attempts=0,
            )
        if self._image_token_budgets and any(image_references(item) for item in request.items):
            return routed.model_copy(update={"estimated_input_tokens": estimated})
        return routed

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        """返回整个路由目录能力的并集, 供入口展示和初步能力快照使用。

        具体请求仍会在 ``_eligible_candidates`` 中筛选真正满足要求的候选, 因此并集声明
        不代表每个候选都支持所有能力。
        """

        return ModelProviderCapabilities(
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
                    self._check_capacity(candidate.route, request)
                )
            except Exception as error:
                classified = classify_provider_error(error, attempts=1)
                self._record_failure(candidate.route.route_id, classified)
                last_error = classified
                local_capacity_rejection = (
                    classified.kind == ProviderErrorKind.CONTEXT_WINDOW and classified.attempts == 0
                )
                if (not classified.retryable and not local_capacity_rejection) or index == len(
                    candidates
                ) - 1:
                    raise classified from error
                continue
            self._record_success(candidate.route.route_id)
            return self._with_routing_metadata(response, candidate.route, index)
        assert last_error is not None
        raise last_error

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        """流式调用候选, 并把选路及降级过程作为显式流事件向上游报告。"""

        candidates = self._eligible_candidates(request)
        selected = candidates[0]
        yield ModelStreamEvent.routed(self._signal(selected.route, request, reason="selected"))
        for index, candidate in enumerate(candidates):
            emitted_content = False
            try:
                routed_request = self._check_capacity(candidate.route, request)
                if isinstance(candidate.provider, StreamingModelProvider):
                    provider_stream = candidate.provider.stream(routed_request)
                    async with aclosing(
                        cast(AsyncGenerator[ModelStreamEvent, None], provider_stream)
                    ) as stream:
                        async for event in stream:
                            if event.type in {"text_delta", "reasoning_delta"} and event.delta:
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
                    for event in ModelStreamEvent.synthesized_from(
                        self._with_routing_metadata(response, candidate.route, index)
                    ):
                        if event.type in {"text_delta", "reasoning_delta"} and event.delta:
                            emitted_content = True
                        yield event
            except Exception as error:
                classified = classify_provider_error(error, attempts=1)
                self._record_failure(candidate.route.route_id, classified)
                local_capacity_rejection = (
                    classified.kind == ProviderErrorKind.CONTEXT_WINDOW and classified.attempts == 0
                )
                if (
                    emitted_content
                    or (not classified.retryable and not local_capacity_rejection)
                    or index == len(candidates) - 1
                ):
                    # 一旦正文已交付就禁止 fallback, 否则第二个模型的输出会接在第一个模型
                    # 的半截文本后, 无法形成可信答案。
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
        """过滤不满足硬约束的候选, 再按预计成本、优先级和 route_id 稳定排序。

        ``route_id`` 是最后的确定性兜底键, 保证相同目录与请求在不同进程中选择同一路由。
        预计成本未知的候选排在已知成本之后; 请求存在费用上限时则直接排除无法估价的候选。
        """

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

    def _estimated_cost(self, route: ModelRoute, request: ModelRequest) -> Decimal | None:
        if (
            route.pricing is None
            or request.estimated_input_tokens is None
            or request.max_output_tokens is None
        ):
            return None
        million = Decimal(1_000_000)
        return (
            Decimal(self._estimate_route_input(route, request))
            * route.pricing.input_usd_per_million_tokens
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
    ) -> ModelRoutingDecision:
        return ModelRoutingDecision(
            route=route,
            reason=reason,
            estimated_cost_usd=self._estimated_cost(route, request),
            fallback_from_route_id=fallback_from_route_id,
            failure_category=failure_category,
        )

    def _record_failure(self, route_id: str, error: ModelProviderError) -> None:
        """累计可恢复失败; 达到阈值后暂时熔断该候选。"""

        if not error.retryable:
            return
        health = self._health[route_id]
        health.failures += 1
        if health.failures >= self._options.failure_threshold:
            health.unhealthy_until = self._monotonic() + self._options.cooldown_seconds

    def _record_success(self, route_id: str) -> None:
        """成功调用后清空连续失败和熔断状态。"""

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
