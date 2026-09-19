"""Phase 2 通用智能体能力基线的轻量数据与汇总逻辑。"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from pathlib import Path
from typing import cast

from pydantic import BaseModel, Field, model_validator

from my_agent.domain.events import SensitivityLevel
from my_agent.evals.models import (
    ArtifactExpectation,
    EvalCaseDefinition,
    EvalDatasetKind,
    EvalDatasetManifest,
    EvalRecord,
)


class CapabilityScenario(StrEnum):
    RESEARCH = "research"
    FILE_DATA = "file_data"
    CODING = "coding"
    WEB_ACTION = "web_action"


class CurrentExpectation(StrEnum):
    SUPPORTED = "supported"
    KNOWN_GAP = "known_gap"


class CapabilityBaselineCase(BaseModel):
    """一个冻结的 Phase 2 基线任务; 正文保留在 Dataset, 不复制到控制事件。"""

    schema_version: int = 1
    task_id: str = Field(min_length=1)
    task_version: int = Field(default=1, ge=1)
    name: str = Field(min_length=1)
    source: str = Field(min_length=1)
    scenario: CapabilityScenario
    prompt: str = Field(min_length=1)
    setup_files: dict[str, str] = Field(default_factory=dict)
    setup_base64_files: dict[str, str] = Field(default_factory=dict)
    required_tools: list[str] = Field(default_factory=list)
    output_contains: list[str] = Field(default_factory=list)
    artifacts: list[ArtifactExpectation] = Field(
        default_factory=lambda: list[ArtifactExpectation]()
    )
    verify_pytest: bool = False
    current_expectation: CurrentExpectation
    gap_reason: str | None = None

    @model_validator(mode="after")
    def validate_gap_reason(self) -> CapabilityBaselineCase:
        if self.current_expectation == CurrentExpectation.KNOWN_GAP and not self.gap_reason:
            raise ValueError("Known-gap baseline cases require gap_reason.")
        if self.current_expectation == CurrentExpectation.SUPPORTED and self.gap_reason is not None:
            raise ValueError("Supported baseline cases cannot declare gap_reason.")
        return self


class ScenarioBaselineSummary(BaseModel):
    attempts: int = Field(ge=0)
    passed: int = Field(ge=0)
    expected_supported: int = Field(ge=0)
    supported_failures: int = Field(ge=0)
    known_gaps: int = Field(ge=0)
    confirmed_gaps: int = Field(ge=0)
    improvements: int = Field(ge=0)


class CapabilityBaselineReport(BaseModel):
    schema_version: int = 1
    dataset_id: str
    dataset_version: int
    dataset_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    attempts: int = Field(ge=0)
    passed: int = Field(ge=0)
    supported_failures: list[str] = Field(default_factory=list)
    confirmed_gaps: list[str] = Field(default_factory=list)
    improvements: list[str] = Field(default_factory=list)
    missing_attempts: list[str] = Field(default_factory=list)
    by_scenario: dict[str, ScenarioBaselineSummary]
    external_comparison_status: str = "not_collected"
    external_comparison_scope: str = "excluded"
    external_comparison_reason: str = (
        "No identity-verified, equivalent-input ChatGPT or Codex product attempts were collected."
    )
    contract_passed: bool


def load_capability_cases(path: Path) -> list[CapabilityBaselineCase]:
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Capability baseline Dataset must be a JSON list.")
    cases = [CapabilityBaselineCase.model_validate(item) for item in cast(list[object], raw)]
    identities = [(case.task_id, case.task_version) for case in cases]
    if len(identities) != len(set(identities)):
        raise ValueError("Capability baseline Dataset contains duplicate task versions.")
    scenarios = {case.scenario for case in cases}
    if scenarios != set(CapabilityScenario):
        missing = sorted(item.value for item in set(CapabilityScenario) - scenarios)
        raise ValueError(f"Capability baseline Dataset is missing scenarios: {missing}")
    return cases


def build_capability_manifest(cases: list[CapabilityBaselineCase]) -> EvalDatasetManifest:
    return EvalDatasetManifest(
        dataset_id="phase2-capability-baseline",
        dataset_version=1,
        name="Phase 2 general-agent capability baseline",
        kind=EvalDatasetKind.CAPABILITY,
        cases=[
            EvalCaseDefinition(
                task_id=case.task_id,
                task_version=case.task_version,
                content_sha256=_case_digest(case),
                family=f"phase2-{case.scenario.value}",
                category=case.scenario.value,
                source=case.source,
                authorization="project-authored-controlled-evaluation",
                sensitivity=SensitivityLevel.INTERNAL,
                success_criteria=_success_criteria(case),
            )
            for case in cases
        ],
    )


def summarize_capability_baseline(
    cases: list[CapabilityBaselineCase],
    records: list[EvalRecord],
    manifest: EvalDatasetManifest,
) -> CapabilityBaselineReport:
    record_by_identity = {(record.task_id, record.task_version): record for record in records}
    supported_failures: list[str] = []
    confirmed_gaps: list[str] = []
    improvements: list[str] = []
    missing_attempts: list[str] = []
    by_scenario: dict[str, ScenarioBaselineSummary] = {}
    for scenario in CapabilityScenario:
        scenario_cases = [case for case in cases if case.scenario == scenario]
        scenario_records = [
            record_by_identity[(case.task_id, case.task_version)]
            for case in scenario_cases
            if (case.task_id, case.task_version) in record_by_identity
        ]
        expected_supported = [
            case
            for case in scenario_cases
            if case.current_expectation == CurrentExpectation.SUPPORTED
        ]
        known_gaps = [
            case
            for case in scenario_cases
            if case.current_expectation == CurrentExpectation.KNOWN_GAP
        ]
        scenario_supported_failures = [
            case.task_id
            for case in expected_supported
            if (record := record_by_identity.get((case.task_id, case.task_version))) is not None
            and not record.grader_passed
        ]
        scenario_confirmed_gaps = [
            case.task_id
            for case in known_gaps
            if (record := record_by_identity.get((case.task_id, case.task_version))) is not None
            and not record.grader_passed
        ]
        scenario_improvements = [
            case.task_id
            for case in known_gaps
            if (record := record_by_identity.get((case.task_id, case.task_version))) is not None
            and record.grader_passed
        ]
        supported_failures.extend(scenario_supported_failures)
        confirmed_gaps.extend(scenario_confirmed_gaps)
        improvements.extend(scenario_improvements)
        by_scenario[scenario.value] = ScenarioBaselineSummary(
            attempts=len(scenario_records),
            passed=sum(record.grader_passed for record in scenario_records),
            expected_supported=len(expected_supported),
            supported_failures=len(scenario_supported_failures),
            known_gaps=len(known_gaps),
            confirmed_gaps=len(scenario_confirmed_gaps),
            improvements=len(scenario_improvements),
        )
    for case in cases:
        if (case.task_id, case.task_version) not in record_by_identity:
            missing_attempts.append(case.task_id)
    return CapabilityBaselineReport(
        dataset_id=manifest.dataset_id,
        dataset_version=manifest.dataset_version,
        dataset_sha256=manifest.digest,
        attempts=len(records),
        passed=sum(record.grader_passed for record in records),
        supported_failures=supported_failures,
        confirmed_gaps=confirmed_gaps,
        improvements=improvements,
        missing_attempts=missing_attempts,
        by_scenario=by_scenario,
        contract_passed=not supported_failures and not missing_attempts,
    )


def _case_digest(case: CapabilityBaselineCase) -> str:
    encoded = json.dumps(
        case.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _success_criteria(case: CapabilityBaselineCase) -> list[str]:
    criteria = [
        *[f"output contains: {value}" for value in case.output_contains],
        *[f"uses tool: {value}" for value in case.required_tools],
        *[f"artifact satisfies contract: {value.path}" for value in case.artifacts],
    ]
    if case.verify_pytest:
        criteria.append("workspace pytest passes")
    return criteria or ["run reaches a terminal, evidence-backed result"]
