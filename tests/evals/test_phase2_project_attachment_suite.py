from __future__ import annotations

import hashlib
import json
from pathlib import Path

from my_agent.domain.events import SensitivityLevel
from my_agent.evals.models import EvalCaseDefinition, EvalDatasetKind, EvalDatasetManifest

DATASET = Path(__file__).with_name("phase2_project_attachment_cases_v1.json")


def test_phase2_project_attachment_dataset_is_frozen_and_has_deterministic_success_criteria() -> (
    None
):
    raw = json.loads(DATASET.read_text(encoding="utf-8"))
    cases = [
        EvalCaseDefinition(
            task_id=item["task_id"],
            task_version=item["task_version"],
            content_sha256=hashlib.sha256(
                json.dumps(item, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            family=item["family"],
            category=item["category"],
            source="project-authored-phase2",
            authorization="controlled-local-project-workspace",
            sensitivity=SensitivityLevel.INTERNAL,
            success_criteria=item["success_criteria"],
        )
        for item in raw
    ]
    manifest = EvalDatasetManifest(
        dataset_id="phase2-project-attachment",
        dataset_version=1,
        name="Phase 2 project and attachment capability",
        kind=EvalDatasetKind.CAPABILITY,
        cases=cases,
    )

    assert len(cases) == 3
    assert {case.category for case in cases} == {"file_data", "security", "artifact"}
    assert all(case.success_criteria for case in cases)
    assert manifest.frozen
    assert len(manifest.digest) == 64
