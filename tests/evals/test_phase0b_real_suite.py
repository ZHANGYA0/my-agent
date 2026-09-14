from __future__ import annotations

import json
from pathlib import Path

import pytest

from my_agent.domain.models import ModelRequest, ModelResponse, TokenUsage, ToolCall
from my_agent.evals.models import (
    EvalDatasetKind,
    RealEvalCase,
    apply_real_case_overrides,
    migrate_real_cases,
)
from my_agent.evals.real_runner import RealEvalRunner


class ScriptedProvider:
    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = iter(responses)

    @property
    def name(self) -> str:
        return "scripted"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return next(self._responses)


def load_cases() -> list[RealEvalCase]:
    path = Path(__file__).with_name("phase0b_real_cases.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [RealEvalCase.model_validate(item) for item in raw]


def test_real_suite_has_thirty_versioned_balanced_cases() -> None:
    cases = load_cases()

    assert len(cases) == 30
    assert len({case.task_id for case in cases}) == 30
    assert {case.task_version for case in cases} == {1}
    assert {case.source for case in cases} == {"project-authored-phase0b"}
    assert {
        category: sum(case.category == category for case in cases)
        for category in {"research", "file", "coding"}
    } == {"research": 10, "file": 10, "coding": 10}
    assert all(case.required_tools for case in cases)
    assert all(case.output_contains or case.artifacts for case in cases)

    manifest = migrate_real_cases(
        cases,
        dataset_id="phase1-real-regression",
        dataset_version=1,
        name="Phase 1 real regression",
        kind=EvalDatasetKind.REGRESSION,
    )
    assert manifest.frozen is True
    assert len(manifest.cases) == 30
    assert len({case.content_sha256 for case in manifest.cases}) == 30
    assert (
        manifest.digest
        == migrate_real_cases(
            cases,
            dataset_id="phase1-real-regression",
            dataset_version=1,
            name="Phase 1 real regression",
            kind=EvalDatasetKind.REGRESSION,
        ).digest
    )


def test_phase1_overrides_create_a_new_frozen_dataset_version() -> None:
    override_path = Path(__file__).with_name("phase1_real_case_overrides.json")
    overrides = [
        RealEvalCase.model_validate(item)
        for item in json.loads(override_path.read_text(encoding="utf-8"))
    ]
    cases = apply_real_case_overrides(load_cases(), overrides)

    assert len(cases) == 30
    assert [(case.task_id, case.task_version) for case in cases if case.task_version > 1] == [
        ("real-coding-09", 2)
    ]
    manifest = migrate_real_cases(
        cases,
        dataset_id="phase1-real-regression",
        dataset_version=2,
        name="Phase 1 real regression",
        kind=EvalDatasetKind.REGRESSION,
    )
    assert manifest.dataset_version == 2
    assert len({case.content_sha256 for case in manifest.cases}) == 30

    with pytest.raises(ValueError, match="increase task_version"):
        apply_real_case_overrides(load_cases(), [load_cases()[-2]])
    assert (
        manifest.digest
        == migrate_real_cases(
            cases,
            dataset_id="phase1-real-regression",
            dataset_version=2,
            name="Phase 1 real regression",
            kind=EvalDatasetKind.REGRESSION,
        ).digest
    )


@pytest.mark.asyncio
async def test_real_runner_records_tools_usage_and_artifact_evidence(tmp_path: Path) -> None:
    case = RealEvalCase(
        task_id="real-runner-contract",
        name="copy normalized value",
        source="test-fixture",
        category="file",
        prompt="Read input.txt, then write result.txt containing its uppercase value.",
        setup_files={"input.txt": "alpha"},
        required_tools=["read_text_file", "write_text_file"],
        output_contains=["TASK_COMPLETE"],
        artifacts=[{"path": "result.txt", "exact_text": "ALPHA"}],
    )
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="read-1", name="read_text_file", arguments={"path": "input.txt"}
                    )
                ],
                usage=TokenUsage(input_tokens=10, output_tokens=2, total_tokens=12),
            ),
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="write-1",
                        name="write_text_file",
                        arguments={"path": "result.txt", "content": "ALPHA"},
                    )
                ],
                usage=TokenUsage(input_tokens=12, output_tokens=4, total_tokens=16),
            ),
            ModelResponse(
                final_text="TASK_COMPLETE",
                usage=TokenUsage(input_tokens=14, output_tokens=2, total_tokens=16),
            ),
        ]
    )
    runner = RealEvalRunner(
        provider,
        model="scripted",
        output_root=tmp_path,
        runtime_snapshot={"suite": "test"},
        instructions="Follow the task.",
    )

    record = await runner.run(case)

    assert record.grader_passed
    assert record.final_status.value == "completed"
    assert record.artifacts == ["result.txt"]
    assert record.input_tokens == 36
    assert record.output_tokens == 8
    assert "pass:tool=read_text_file" in record.grader_evidence
    assert "pass:tool=write_text_file" in record.grader_evidence
    assert "pass:artifact_exact=result.txt" in record.grader_evidence


@pytest.mark.asyncio
async def test_python_source_checks_ignore_formatting_whitespace(tmp_path: Path) -> None:
    case = RealEvalCase(
        task_id="python-whitespace-contract",
        name="accept equivalent operator formatting",
        source="test-fixture",
        category="coding",
        prompt="Write retry.py.",
        required_tools=["write_text_file"],
        output_contains=["TASK_COMPLETE"],
        artifacts=[
            {
                "path": "retry.py",
                "required_substrings": ["2 ** index"],
                "python_symbols": ["retry_delays"],
            }
        ],
    )
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="write-python",
                        name="write_text_file",
                        arguments={
                            "path": "retry.py",
                            "content": (
                                "def retry_delays(attempts: int) -> list[int]:\n"
                                "    return [2**index for index in range(attempts)]\n"
                            ),
                        },
                    )
                ]
            ),
            ModelResponse(final_text="TASK_COMPLETE"),
        ]
    )
    runner = RealEvalRunner(
        provider,
        model="scripted",
        output_root=tmp_path,
        runtime_snapshot={"suite": "test"},
        instructions="Follow the task.",
    )

    record = await runner.run(case)

    assert record.grader_passed
    assert "pass:artifact_contains=retry.py:2 ** index" in record.grader_evidence


@pytest.mark.asyncio
async def test_python_source_checks_accept_versioned_equivalent_implementations(
    tmp_path: Path,
) -> None:
    case = RealEvalCase(
        task_id="python-equivalent-contract",
        task_version=2,
        name="accept equivalent dictionary merge",
        source="test-fixture",
        category="coding",
        prompt="Write merge_settings.py.",
        required_tools=["write_text_file"],
        output_contains=["TASK_COMPLETE"],
        artifacts=[
            {
                "path": "merge_settings.py",
                "required_any_substrings": [["update", "{**defaults, **overrides}"]],
                "python_symbols": ["merge_settings"],
            }
        ],
    )
    provider = ScriptedProvider(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="write-python",
                        name="write_text_file",
                        arguments={
                            "path": "merge_settings.py",
                            "content": (
                                "def merge_settings(defaults: dict[str, object], "
                                "overrides: dict[str, object]) -> dict[str, object]:\n"
                                "    return {**defaults, **overrides}\n"
                            ),
                        },
                    )
                ]
            ),
            ModelResponse(final_text="TASK_COMPLETE"),
        ]
    )
    runner = RealEvalRunner(
        provider,
        model="scripted",
        output_root=tmp_path,
        runtime_snapshot={"suite": "test"},
        instructions="Follow the task.",
    )

    record = await runner.run(case)

    assert record.grader_passed
    assert any(item.startswith("pass:artifact_contains_any=") for item in record.grader_evidence)
