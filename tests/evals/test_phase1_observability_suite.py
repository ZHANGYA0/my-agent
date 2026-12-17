from __future__ import annotations

import json
from pathlib import Path


def test_versioned_phase1_observability_cases_have_implemented_evidence() -> None:
    root = Path(__file__).parents[2]
    cases: list[dict[str, str]] = json.loads(
        Path(__file__).with_name("phase1_observability_cases.json").read_text(encoding="utf-8")
    )
    semantics = (root / "src/my_agent/observability/semantics.py").read_text(encoding="utf-8")
    sdk = (root / "src/my_agent/observability/sdk.py").read_text(encoding="utf-8")
    adapter = (root / "src/my_agent/observability/opentelemetry.py").read_text(encoding="utf-8")
    phoenix = (root / "src/my_agent/observability/phoenix.py").read_text(encoding="utf-8")
    slo = (root / "docs/development/phase-1-observability-slo.md").read_text(encoding="utf-8")
    outcomes = {
        "phase1-observability-span-coverage": all(
            value in semantics
            for value in (
                "agent.turn",
                "agent.context",
                "agent.policy",
                "agent.approval",
                "agent.sandbox",
                "agent.storage",
            )
        ),
        "phase1-observability-event-metrics": "EventMetricProjector"
        in (root / "src/my_agent/storage/projecting_store.py").read_text(encoding="utf-8"),
        "phase1-observability-local-redaction": "trust_env=False" in phoenix
        and "_ALLOWED_ATTRIBUTES" in adapter
        and "follow_redirects=False" in phoenix,
        "phase1-observability-local-phoenix": "BatchSpanProcessor" in sdk
        and "openinference.span.kind" in phoenix
        and "/v1/traces" in phoenix,
        "phase1-observability-slo-contract": all(
            value in slo
            for value in ("观测窗口", "最小样本", "数据源", "排除规则", "负责人", "告警与发布影响")
        ),
    }
    assert {case["case_id"] for case in cases} == set(outcomes)
    assert all(outcomes.values())
