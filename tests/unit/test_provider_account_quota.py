"""Deterministic replay of provider payment exhaustion; no external requests."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx
import pytest
from openai import APIStatusError

from my_agent.domain.models import ModelRequest
from my_agent.evals.gdpval import provider_blocker
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions, classify_provider_error


def sdk_error(status=402):
    body = {
        "error": {
            "message": "Insufficient Balance",
            "type": "insufficient_balance_error",
            "param": None,
            "code": "invalid_request_error",
        }
    }
    response = httpx.Response(
        status, json=body, request=httpx.Request("POST", "https://provider.example/v1/responses")
    )
    return APIStatusError("Insufficient Balance", response=response, body=body)


def test_real_sdk402_is_typed_nonretryable_account_blocker():
    error = classify_provider_error(sdk_error(), attempts=1)
    assert error.kind == ProviderErrorKind.ACCOUNT_QUOTA
    assert error.retryable is False
    assert error.attempts == 1


def test_ordinary429_remains_a_rate_limit_not_an_account_blocker():
    error = classify_provider_error(sdk_error(429), attempts=1)
    assert error.kind == ProviderErrorKind.RATE_LIMIT
    assert error.retryable is True


@pytest.mark.asyncio
async def test_gateway_does_not_retry_or_sleep_for_payment_error():
    class Provider:
        name = "offline-payment-fixture"
        calls = 0

        async def generate(self, request):
            self.calls += 1
            raise sdk_error()

    async def no_sleep(seconds):
        pytest.fail("An account payment failure must not back off and retry")

    provider = Provider()
    gateway = ModelGateway(provider, ModelGatewayOptions(max_attempts=3), sleep=no_sleep)
    with pytest.raises(ModelProviderError) as caught:
        await gateway.generate(ModelRequest(model="fixture", instructions="fixture", items=[]))
    assert caught.value.kind == ProviderErrorKind.ACCOUNT_QUOTA
    assert provider.calls == 1


def quota_result():
    return {
        "status": "failed",
        "exception": None,
        "failure_events": [
            {
                "type": "model.failed",
                "payload": {
                    "category": "fatal",
                    "error": (
                        "ModelProviderError: APIStatusError: Error code: 402 - Insufficient Balance"
                    ),
                },
            }
        ],
    }


def test_historical_untyped_sdk402_stops_batch():
    assert provider_blocker(quota_result()) == "provider_account_quota"


def test_typed_error_stops_without_sdk_specific_text():
    x = {"failure_events": [{"type": "model.failed", "payload": {"category": "account_quota"}}]}
    assert provider_blocker(x) == "provider_account_quota"


@pytest.mark.parametrize(
    "result",
    [
        {"output": "The user's financial balance is insufficient"},
        {
            "failure_events": [
                {"type": "tool.failed", "payload": {"error": "ModelProviderError: Error code: 402"}}
            ]
        },
        {
            "failure_events": [
                {"type": "model.failed", "payload": {"category": "rate_limit", "error": "HTTP429"}}
            ]
        },
        {"failure_events": [{"type": "run.failed", "payload": {"error": "Ordinary task error"}}]},
    ],
)
def test_task_text_web_paywalls_and_temporary_rate_limits_do_not_stop_as_account_quota(result):
    assert provider_blocker(result) is None


@pytest.mark.parametrize(
    "provider_failure",
    [
        quota_result(),
        {
            "status": "failed",
            "exception": None,
            "failure_events": [
                {
                    "type": "model.failed",
                    "payload": {
                        "category": "invalid_request",
                        "error": (
                            "ModelProviderError: Error code: 400 - "
                            "{'error': {'code': 'InvalidSubscription'}}"
                        ),
                    },
                }
            ],
        },
    ],
)
def test_actual_dispatcher_stops_new_cases_after_quota_and_drains_inflight(
    tmp_path,
    monkeypatch,
    provider_failure,
):
    """Run the real two-worker dispatcher with local synthetic child receipts."""
    script = Path(__file__).resolve().parents[2] / "scripts/run_gdpval_eval.py"
    spec = importlib.util.spec_from_file_location("gdpval_quota_dispatch_test", script)
    runner = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(runner)
    plan = {"concurrency": 2, "rows": [{"task_id": "task-" + str(i)} for i in range(10)]}
    for row in plan["rows"]:
        (tmp_path / "cases" / row["task_id"]).mkdir(parents=True)
    for name in ["batch-plan.json", "source-manifest.json"]:
        (tmp_path / name).write_text("{}")
    (tmp_path / "environment-readiness.json").write_text('{"passed": true}')
    monkeypatch.setattr(runner, "verify_snapshot", lambda out: plan)

    class Usage:
        free = 20 * 1024**3

    monkeypatch.setattr(runner.shutil, "disk_usage", lambda path: Usage())
    launched = []

    class Process:
        pid = 12345

        def __init__(self, args, **kwargs):
            task = args[-1]
            launched.append(task)
            result = {**provider_failure, "deliverables": [], "Agent_seconds": 0.01}
            (tmp_path / "cases" / task / "result.json").write_text(json.dumps(result))

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(runner.subprocess, "Popen", Process)
    runner.dispatch(tmp_path)
    assert set(launched) <= {"task-0", "task-1"}
    assert len(launched) <= 2
    terminal = json.loads((tmp_path / "batch-terminal.json").read_text())
    assert terminal["all_selected_terminal"] is False
    assert all(row["stop_scheduling"] is True for row in terminal["rows"])
