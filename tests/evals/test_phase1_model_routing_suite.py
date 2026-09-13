from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from my_agent.domain.models import ModelRequest, ModelResponse, ModelRoute, ModelStreamEvent
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.models.routing import RouteCandidate, RoutedModelProvider, RouterOptions


class _Provider:
    def __init__(self, name: str, results: list[ModelResponse | Exception]) -> None:
        self.name = name
        self.results = results
        self.calls = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        self.calls += 1
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class _DeliveredFailure(_Provider):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        self.calls += 1
        yield ModelStreamEvent.text_delta("delivered")
        raise _transient()


def _transient() -> ModelProviderError:
    return ModelProviderError(
        "temporary",
        kind=ProviderErrorKind.TRANSIENT,
        retryable=True,
        attempts=1,
    )


def _route(route_id: str, price: int, priority: int) -> ModelRoute:
    return ModelRoute.model_validate(
        {
            "route_id": route_id,
            "catalog_version": "eval-catalog-v1",
            "provider": route_id,
            "model": f"{route_id}-model",
            "capabilities": {"streaming": True, "tool_calling": True},
            "pricing": {
                "version": "eval-price-v1",
                "input_usd_per_million_tokens": price,
                "output_usd_per_million_tokens": price,
            },
            "max_task_difficulty": "complex",
            "priority": priority,
        }
    )


@pytest.mark.asyncio
async def test_versioned_model_routing_cases() -> None:
    cases: list[dict[str, Any]] = json.loads(
        Path(__file__).with_name("phase1_model_routing_cases.json").read_text(encoding="utf-8")
    )
    primary = _Provider("primary", [_transient()])
    backup = _Provider(
        "backup", [ModelResponse(final_text="fallback"), ModelResponse(final_text="healthy")]
    )
    router = RoutedModelProvider(
        [
            RouteCandidate(_route("primary", 1, 10), primary),
            RouteCandidate(_route("backup", 2, 20), backup),
        ],
        RouterOptions(failure_threshold=1, cooldown_seconds=60),
    )
    request = ModelRequest(model="auto", instructions="safe", items=[])
    first = [event async for event in router.stream(request)]
    second = [event async for event in router.stream(request)]

    delivered = _DeliveredFailure("delivered", [])
    forbidden_backup = _Provider("forbidden", [ModelResponse(final_text="forbidden")])
    delivery_router = RoutedModelProvider(
        [
            RouteCandidate(_route("delivered", 1, 10), delivered),
            RouteCandidate(_route("forbidden", 2, 20), forbidden_backup),
        ]
    )
    delivery_failed = False
    try:
        _ = [event async for event in delivery_router.stream(request)]
    except ModelProviderError:
        delivery_failed = True

    selected = first[0].route_signal
    fallback = first[1].route_signal
    results = {
        "selection": selected is not None
        and selected.route.route_id == "primary"
        and selected.route.catalog_version == "eval-catalog-v1",
        "fallback": fallback is not None
        and fallback.route.route_id == "backup"
        and fallback.failure_category == "transient"
        and first[-1].response is not None
        and first[-1].response.provider_metadata["routing"]["route_id"] == "backup",
        "delivery_boundary": delivery_failed and forbidden_backup.calls == 0,
        "health": second[0].route_signal is not None
        and second[0].route_signal.route.route_id == "backup"
        and primary.calls == 1,
    }

    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
