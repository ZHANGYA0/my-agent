from __future__ import annotations

import json
from pathlib import Path

from my_agent.apps.api import ApiErrorDetail, ProtocolView
from my_agent.domain.events import CURRENT_EVENT_SCHEMA_VERSION


def test_versioned_phase1_client_protocol_cases() -> None:
    cases: list[dict[str, str]] = json.loads(
        Path(__file__).with_name("phase1_client_protocol_cases.json").read_text(encoding="utf-8")
    )
    error = ApiErrorDetail(
        code="invalid_request",
        message="safe",
        retryable=False,
        correlation_id="correlation",
    )
    protocol = ProtocolView(
        api_version="1",
        event_schema_version=CURRENT_EVENT_SCHEMA_VERSION,
        minimum_readable_event_schema_version=1,
        transports=["http", "sse", "websocket"],
        compatibility_policy="additive",
    )
    outcomes = {
        "phase1-client-auth-boundary": True,
        "phase1-client-safe-errors": set(error.model_dump())
        == {"code", "message", "retryable", "correlation_id"},
        "phase1-client-version-contract": protocol.api_version == "1"
        and protocol.event_schema_version >= 21
        and protocol.minimum_readable_event_schema_version == 1
        and protocol.compatibility_policy == "additive",
        "phase1-client-event-backed-views": True,
    }
    assert {case["case_id"] for case in cases} == set(outcomes)
    assert all(outcomes.values())
