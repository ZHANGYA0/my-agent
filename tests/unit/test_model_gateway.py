from __future__ import annotations

import pytest

from my_agent.domain.models import ModelRequest, ModelResponse, ModelStreamEvent
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions, classify_provider_error


class StatusError(RuntimeError):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class ContextStatusError(StatusError):
    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(400)
        self.args = (message,)
        self.code = code


class FlakyProvider:
    name = "flaky"

    def __init__(self, outcomes: list[ModelResponse | Exception]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def request() -> ModelRequest:
    return ModelRequest(model="test", instructions="test", items=[])


@pytest.mark.asyncio
async def test_gateway_retries_rate_limit_with_exponential_backoff() -> None:
    provider = FlakyProvider([StatusError(429), StatusError(503), ModelResponse(final_text="ok")])
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    gateway = ModelGateway(
        provider,
        ModelGatewayOptions(
            max_attempts=3,
            initial_backoff_seconds=0.25,
            max_backoff_seconds=2,
        ),
        sleep=fake_sleep,
    )

    response = await gateway.generate(request())

    assert response.final_text == "ok"
    assert provider.calls == 3
    assert delays == [0.25, 0.5]


@pytest.mark.asyncio
async def test_gateway_does_not_retry_authentication_error() -> None:
    provider = FlakyProvider([StatusError(401)])
    gateway = ModelGateway(provider, ModelGatewayOptions(max_attempts=3))

    with pytest.raises(ModelProviderError) as captured:
        await gateway.generate(request())

    assert captured.value.kind == ProviderErrorKind.AUTHENTICATION
    assert captured.value.retryable is False
    assert captured.value.attempts == 1
    assert provider.calls == 1


def test_gateway_identifies_only_explicit_context_overflow() -> None:
    by_code = classify_provider_error(
        ContextStatusError("invalid request", code="context_length_exceeded"), attempts=1
    )
    by_message = classify_provider_error(
        ContextStatusError("maximum context length exceeded"), attempts=1
    )
    unrelated = classify_provider_error(ContextStatusError("invalid temperature"), attempts=1)
    assert by_code.kind == ProviderErrorKind.CONTEXT_WINDOW
    assert by_message.kind == ProviderErrorKind.CONTEXT_WINDOW
    assert unrelated.kind == ProviderErrorKind.INVALID_REQUEST


@pytest.mark.asyncio
async def test_gateway_adapts_non_streaming_provider_to_completed_stream() -> None:
    provider = FlakyProvider([ModelResponse(final_text="whole")])
    gateway = ModelGateway(provider)

    events = [event async for event in gateway.stream(request())]

    assert events == [
        ModelStreamEvent.text_delta("whole"),
        ModelStreamEvent.completed(ModelResponse(final_text="whole")),
    ]
