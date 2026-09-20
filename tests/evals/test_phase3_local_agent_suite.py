from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, cast

from my_agent.domain.events import SensitivityLevel
from my_agent.evals.models import EvalCaseDefinition, EvalDatasetKind, EvalDatasetManifest

DATASET = Path(__file__).with_name("phase3_local_agent_cases_v1.json")


def test_phase3_local_agent_dataset_is_frozen_and_requires_two_rounds() -> None:
    document = cast(dict[str, Any], json.loads(DATASET.read_text(encoding="utf-8")))
    raw_cases = cast(list[dict[str, Any]], document["cases"])
    cases = [
        EvalCaseDefinition(
            task_id=str(item["task_id"]),
            task_version=int(item["task_version"]),
            content_sha256=hashlib.sha256(
                json.dumps(item, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            family=str(item["family"]),
            category=str(item["category"]),
            source="project-authored-phase3",
            authorization="controlled-local-workspaces",
            sensitivity=SensitivityLevel.INTERNAL,
            success_criteria=cast(list[str], item["success_criteria"]),
        )
        for item in raw_cases
    ]
    manifest = EvalDatasetManifest(
        dataset_id=str(document["dataset_id"]),
        dataset_version=int(document["dataset_version"]),
        name="Phase 3 local TUI Agent exit suite",
        kind=EvalDatasetKind.REGRESSION,
        cases=cases,
    )

    assert int(document["required_consecutive_rounds"]) == 2
    assert {case.category for case in cases} == {
        "file-data",
        "code",
        "isolated-local-tool",
    }
    assert all(len(case.success_criteria) >= 2 for case in cases)
    assert manifest.frozen
    assert len(manifest.digest) == 64
