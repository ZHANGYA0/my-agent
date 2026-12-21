"""Local replay of an account subscription rejection; no model requests."""

import json

import pytest

from my_agent.evals.gdpval import provider_blocker


def receipt(error, event_type="model.failed"):
    return {
        "failure_events": [
            {
                "type": event_type,
                "payload": {
                    "category": "invalid_request",
                    "error": error,
                },
            }
        ]
    }


@pytest.mark.parametrize("serialize", [repr, json.dumps])
@pytest.mark.parametrize("event_type", ["model.failed", "run.failed"])
def test_structured_subscription_rejection_stops_dispatch(serialize, event_type):
    body = {"error": {"code": "InvalidSubscription", "message": "Subscription unavailable"}}
    message = "ModelProviderError: ArkBadRequestError: Error code: 400 - " + serialize(body)
    assert provider_blocker(receipt(message, event_type)) == "provider_subscription"


@pytest.mark.parametrize(
    "result",
    [
        receipt("ModelProviderError: Error code: 400 - {'error': {'code': 'InvalidRequest'}}"),
        receipt("ModelProviderError: Error code: 400 - InvalidSubscription mentioned in task text"),
        receipt("Error code: 400 - {'code': 'InvalidSubscription'}"),
        receipt("ModelProviderError: Error code: 429 - {'code': 'InvalidSubscription'}"),
        receipt(
            "ModelProviderError: Error code: 400 - {'code': 'InvalidSubscription'}", "tool.failed"
        ),
        {"output": "ModelProviderError: Error code: 400 - {'code': 'InvalidSubscription'}"},
    ],
)
def test_other_failures_and_untrusted_text_do_not_become_subscription_blockers(result):
    assert provider_blocker(result) is None
