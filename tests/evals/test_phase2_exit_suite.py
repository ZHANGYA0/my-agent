from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, cast

from my_agent.domain.events import SensitivityLevel
from my_agent.evals.models import EvalCaseDefinition, EvalDatasetKind, EvalDatasetManifest

DATASET = Path(__file__).with_name("phase2_exit_cases_v1.json")


def test_phase2_exit_dataset_is_frozen_and_requires_two_complete_rounds() -> None:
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
            source="project-authored-phase2",
            authorization="controlled-local-fixtures",
            sensitivity=SensitivityLevel.INTERNAL,
            success_criteria=cast(list[str], item["success_criteria"]),
        )
        for item in raw_cases
    ]
    manifest = EvalDatasetManifest(
        dataset_id=str(document["dataset_id"]),
        dataset_version=int(document["dataset_version"]),
        name="Phase 2 general-agent exit suite",
        kind=EvalDatasetKind.REGRESSION,
        cases=cases,
    )

    assert int(document["required_consecutive_rounds"]) == 2
    assert len(cases) == 4
    assert {case.category for case in cases} == {
        "research",
        "file-data",
        "code",
        "browser",
    }
    assert all(case.success_criteria for case in cases)
    assert manifest.frozen
    assert len(manifest.digest) == 64
