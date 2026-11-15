from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelRequest,
    ModelResponse,
    ModelRoute,
    ModelStreamEvent,
    TokenUsage,
)
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.models.routing import RouteCandidate, RoutedModelProvider, RouterOptions
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class _Provider:
    def __init__(self, name: str, responses: list[ModelResponse | Exception]) -> None:
        self.name = name
        self.responses = responses
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class _DeltaThenFailure(_Provider):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        yield ModelStreamEvent.text_delta("delivered")
        raise ModelProviderError(
            "stream failed",
            kind=ProviderErrorKind.TRANSIENT,
            retryable=True,
            attempts=1,
        )


def _route(
    route_id: str,
    *,
    provider: str,
    model: str,
    price: str,
    reasoning: bool = False,
    cache: bool = False,
    difficulty: str = "complex",
    priority: int = 100,
) -> ModelRoute:
    return ModelRoute.model_validate(
        {
            "route_id": route_id,
            "catalog_version": "catalog-v1",
            "provider": provider,
            "model": model,
            "capabilities": {
                "streaming": True,
                "tool_calling": True,
                "reasoning_effort": reasoning,
                "prompt_caching": cache,
            },
            "pricing": {
                "version": "price-v1",
                "input_usd_per_million_tokens": price,
                "output_usd_per_million_tokens": price,
            },
            "max_task_difficulty": difficulty,
            "priority": priority,
        }
    )


def _transient() -> ModelProviderError:
    return ModelProviderError(
        "temporary",
        kind=ProviderErrorKind.TRANSIENT,
        retryable=True,
        attempts=1,
    )


@pytest.mark.asyncio
async def test_router_selects_cheapest_healthy_capable_route() -> None:
    costly = _Provider("costly", [ModelResponse(final_text="costly")])
    cheap = _Provider("cheap", [ModelResponse(final_text="cheap")])
    router = RoutedModelProvider(
        [
            RouteCandidate(_route("costly", provider="p1", model="m1", price="10"), costly),
            RouteCandidate(_route("cheap", provider="p2", model="m2", price="1"), cheap),
        ]
    )
    request = ModelRequest(
        model="auto",
        instructions="safe",
        items=[],
        max_output_tokens=100,
        estimated_input_tokens=100,
        remaining_cost_usd=Decimal("0.01"),
    )

    events = [event async for event in router.stream(request)]

    assert events[0].route_signal and events[0].route_signal.route.route_id == "cheap"
    assert cheap.requests[0].model == "m2"
    assert costly.requests == []
    assert events[-1].response and events[-1].response.final_text == "cheap"


def test_router_preflight_uses_selected_route_window_not_smallest_candidate() -> None:
    large = _route("large", provider="p1", model="m1", price="1")
    small = _route("small", provider="p2", model="m2", price="2")
    large.context_window_tokens = 8_192
    small.context_window_tokens = 4_096
    router = RoutedModelProvider(
        [
            RouteCandidate(large, _Provider("large", [])),
            RouteCandidate(small, _Provider("small", [])),
        ]
    )
    budget = router.context_budget(
        ModelRequest(
            model="auto",
            instructions="safe",
            items=[],
            max_output_tokens=512,
            estimated_input_tokens=2_000,
        )
    )
    assert budget.input_budget == 5_632


@pytest.mark.asyncio
async def test_router_filters_reasoning_cache_and_difficulty() -> None:
    basic = _Provider("basic", [ModelResponse(final_text="unused")])
    capable = _Provider("capable", [ModelResponse(final_text="ok")])
    router = RoutedModelProvider(
        [
            RouteCandidate(
                _route(
                    "basic",
                    provider="p1",
                    model="m1",
                    price="1",
                    difficulty="standard",
                ),
                basic,
            ),
            RouteCandidate(
                _route(
                    "capable",
                    provider="p2",
                    model="m2",
                    price="2",
                    reasoning=True,
                    cache=True,
                ),
                capable,
            ),
        ]
    )

    response = await router.generate(
        ModelRequest(
            model="auto",
            instructions="safe",
            items=[],
            reasoning_effort="high",
            require_prompt_caching=True,
            task_difficulty="complex",
        )
    )

    assert response.final_text == "ok"
    assert basic.requests == []
    assert capable.requests[0].reasoning_effort == "high"


@pytest.mark.asyncio
async def test_router_falls_back_only_before_content_and_opens_health_circuit() -> None:
    primary = _Provider("primary", [_transient()])
    backup = _Provider(
        "backup", [ModelResponse(final_text="backup"), ModelResponse(final_text="again")]
    )
    router = RoutedModelProvider(
        [
            RouteCandidate(
                _route("primary", provider="p1", model="m1", price="1", priority=10),
                primary,
            ),
            RouteCandidate(
                _route("backup", provider="p2", model="m2", price="2", priority=20),
                backup,
            ),
        ],
        RouterOptions(failure_threshold=1, cooldown_seconds=60),
    )
    request = ModelRequest(model="auto", instructions="safe", items=[])

    first = [event async for event in router.stream(request)]
    second = [event async for event in router.stream(request)]

    assert [event.type for event in first[:2]] == ["route_selected", "route_fallback"]
    assert first[1].route_signal
    assert first[1].route_signal.failure_category == "transient"
    assert first[-1].response
    assert first[-1].response.provider_metadata["routing"]["fallback_count"] == 1
    assert second[0].route_signal and second[0].route_signal.route.route_id == "backup"
    assert len(primary.requests) == 1


@pytest.mark.asyncio
async def test_fallback_skips_route_that_cannot_fit_request() -> None:
    primary = _Provider("primary", [_transient()])
    too_small = _Provider("too-small", [ModelResponse(final_text="must not run")])
    roomy = _Provider("roomy", [ModelResponse(final_text="fits")])
    router = RoutedModelProvider(
        [
            RouteCandidate(
                _route("primary", provider="p1", model="m1", price="1").model_copy(
                    update={"context_window_tokens": 8_192}
                ),
                primary,
            ),
            RouteCandidate(
                _route("too-small", provider="p2", model="m2", price="2").model_copy(
                    update={"context_window_tokens": 4_096}
                ),
                too_small,
            ),
            RouteCandidate(
                _route("roomy", provider="p3", model="m3", price="3").model_copy(
                    update={"context_window_tokens": 8_192}
                ),
                roomy,
            ),
        ]
    )
    request = ModelRequest(
        model="auto",
        instructions="safe",
        items=[],
        max_output_tokens=512,
        estimated_input_tokens=2_500,
    )
    events = [event async for event in router.stream(request)]
    assert [event.route_signal.route.route_id for event in events if event.route_signal] == [
        "primary",
        "too-small",
        "roomy",
    ]
    assert not too_small.requests
    assert len(roomy.requests) == 1
    assert events[-1].response and events[-1].response.final_text == "fits"


@pytest.mark.asyncio
async def test_router_does_not_fallback_after_text_delivery() -> None:
    primary = _DeltaThenFailure("primary", [])
    backup = _Provider("backup", [ModelResponse(final_text="must not run")])
    router = RoutedModelProvider(
        [
            RouteCandidate(
                _route("primary", provider="p1", model="m1", price="1", priority=10),
                primary,
            ),
            RouteCandidate(
                _route("backup", provider="p2", model="m2", price="2", priority=20),
                backup,
            ),
        ]
    )

    with pytest.raises(ModelProviderError, match="stream failed"):
        _ = [
            event
            async for event in router.stream(
                ModelRequest(model="auto", instructions="safe", items=[])
            )
        ]

    assert backup.requests == []


@pytest.mark.asyncio
async def test_runtime_persists_route_and_fallback_as_correlated_facts(
    tmp_path: Path,
) -> None:
    primary = _Provider("primary", [_transient()])
    backup = _Provider(
        "backup", [ModelResponse(final_text="done", usage=TokenUsage(output_tokens=2))]
    )
    router = RoutedModelProvider(
        [
            RouteCandidate(
                _route("primary", provider="p1", model="m1", price="1", priority=10),
                primary,
            ),
            RouteCandidate(
                _route("backup", provider="p2", model="m2", price="2", priority=20),
                backup,
            ),
        ]
    )
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=router,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
    )

    events = [event async for event in runtime.start("route", model="auto", instructions="safe")]

    started = next(event for event in events if event.type == EventType.MODEL_STARTED)
    selected = next(event for event in events if event.type == EventType.MODEL_ROUTE_SELECTED)
    fallback = next(event for event in events if event.type == EventType.MODEL_FALLBACK)
    completed = next(event for event in events if event.type == EventType.MODEL_COMPLETED)
    assert {selected.model_call_id, fallback.model_call_id, completed.model_call_id} == {
        started.model_call_id
    }
    assert selected.payload["route_id"] == "primary"
    assert fallback.payload["route_id"] == "backup"
    assert fallback.payload["failure_category"] == "transient"
    state = reduce_run(events)
    assert state.output == "done"
    assert state.estimated_cost_usd == Decimal("0.000004")
