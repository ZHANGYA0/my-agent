from __future__ import annotations

import json
from pathlib import Path


def test_versioned_phase1_workbench_cases_have_built_and_tested_features() -> None:
    root = Path(__file__).parents[2]
    cases: list[dict[str, str]] = json.loads(
        Path(__file__).with_name("phase1_workbench_cases.json").read_text(encoding="utf-8")
    )
    app_source = (root / "web" / "src" / "App.tsx").read_text(encoding="utf-8")
    api_source = (root / "web" / "src" / "api.ts").read_text(encoding="utf-8")
    built_index = root / "src" / "my_agent" / "apps" / "web_dist" / "index.html"
    outcomes = {
        "phase1-workbench-conversation-inspection": "recentConversations" in app_source
        and "loadConversation" in app_source
        and "schema_version" in (root / "web" / "src" / "protocol.ts").read_text(encoding="utf-8"),
        "phase1-workbench-execution-pipeline": "buildExecutionPipeline" in app_source
        and "执行链路" in app_source
        and "streamFollowUp" not in app_source,
        "phase1-workbench-artifact-delivery": "api.download" in app_source
        and "/preview" in api_source,
        "phase1-workbench-sensitive-client-state": "localStorage" not in app_source
        and "includeRestricted" in app_source,
    }
    assert built_index.is_file()
    assert {case["case_id"] for case in cases} == set(outcomes)
    assert all(outcomes.values())
