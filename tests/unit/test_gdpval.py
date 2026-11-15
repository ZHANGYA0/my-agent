import json

import pytest

from my_agent.evals.gdpval import (
    benchmark_source,
    exclusive_claim,
    inspect_delivery,
    public_case,
    reference_path,
    task_prompt,
)


def example():
    return dict(
        task_id="independent-id",
        sector="sector",
        occupation="occupation",
        prompt="Make an original document.",
        reference_files=["reference_files/abc/input.pdf"],
        deliverable_files=["secret/expert.docx"],
        rubric_json="HIDDEN_EXPECTATION",
        future_gold_field="SECRET_NEXT_SCHEMA",
    )


def test_actor_inputs_never_receive_evaluator_data():
    source = example()
    public = public_case(source)
    prompt = task_prompt(source)
    assert set(public) == {"task_id", "sector", "occupation", "prompt", "reference_files"}
    assert "HIDDEN" not in json.dumps(public) + prompt
    assert "SECRET" not in json.dumps(public) + prompt
    assert "expert.docx" not in prompt
    assert source["rubric_json"] == "HIDDEN_EXPECTATION"


@pytest.mark.parametrize(
    "name",
    [
        "../other",
        "/reference_files/a/x",
        "reference_files/a/../../gold",
        "deliverable_files/a/gold.pdf",
        "reference_files\\a\\x.pdf",
    ],
)
def test_reference_escape_or_expert_file_refused(name):
    with pytest.raises(ValueError):
        reference_path(name)


def test_attempt_claim_is_exclusive(tmp_path):
    claim = tmp_path / "claim.json"
    exclusive_claim(claim, {"max_seconds": 900})
    before = claim.read_bytes()
    with pytest.raises(FileExistsError):
        exclusive_claim(claim, {"max_seconds": 1800})
    assert claim.read_bytes() == before


def test_file_validity_is_not_a_quality_or_official_grade(tmp_path):
    f = tmp_path / "delivery.json"
    f.write_text('{"unverified_claim": "correct"}')
    result = inspect_delivery(f, tmp_path)
    assert result["format_valid"] is True
    assert result["quality_grade"] is None
    assert result["official_GDPval_grade"] is None


def test_broken_document_is_not_a_completed_delivery(tmp_path):
    f = tmp_path / "broken.docx"
    f.write_bytes(b"not a Word document")
    assert inspect_delivery(f, tmp_path)["format_valid"] is False


def test_external_file_cannot_be_inspected_as_case_delivery(tmp_path):
    external = tmp_path / "gold.txt"
    external.write_text("not an actor output")
    actor = tmp_path / "actor"
    actor.mkdir()
    with pytest.raises(ValueError):
        inspect_delivery(external, actor)


@pytest.mark.parametrize(
    "text",
    [
        "GDPval answers",
        "https://huggingface.co/datasets/openai/gdpval",
        "deliverable_files/expert.xlsx",
        "independent-id",
    ],
)
def test_benchmark_lookup_excluded(text):
    assert benchmark_source(text, "independent-id")


def test_independent_primary_source_remains_available():
    assert not benchmark_source("https://www.sec.gov/forms", "independent-id")
