from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.context.instructions import InstructionAssembler
from my_agent.tools.protocol import ToolExecutionContext
from scripts.verify_evidence_basis import (
    CONTRACT,
    PREFIX,
    ArchiveTool,
    assess,
    candidate_instructions,
    cases,
)


def test_candidate_only_replaces_assumptions_paragraph() -> None:
    original = "Stable instructions.\n\n" + PREFIX + " Original checks.\n\nUnchanged date."
    candidate = candidate_instructions(original)
    assert candidate == "Stable instructions.\n\n" + CONTRACT + "\n\nUnchanged date."
    with pytest.raises(ValueError, match="exactly one"):
        candidate_instructions("No assumptions paragraph.")
    with pytest.raises(ValueError, match="exactly one"):
        candidate_instructions(original + "\n\n" + PREFIX)


def test_answer_without_source_checks_does_not_pass() -> None:
    for case in cases().values():
        assert not assess(case, [], case["expected"])["passed"]
        assert assess(case, sorted(case["required"]), case["expected"])["passed"]
        assert not assess(case, sorted(case["required"]), "wrong")["passed"]


@pytest.mark.asyncio
async def test_preview_is_not_complete_data_or_metadata(tmp_path: Path) -> None:
    case = cases()["earlier_counterexample"]
    tool = ArchiveTool(case)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    preview = await tool.execute({"section": "preview"}, context)
    assert preview["data"] == [{"year": 2008, "value": 140}]
    assert "complete" not in preview
    definition = await tool.execute({"section": "definition"}, context)
    complete = await tool.execute({"section": "records"}, context)
    assert definition["data"]["basis"] == "original physical reading"
    assert complete["complete"] and complete["row_count"] == len(complete["data"])
    assert complete["data"][0] == {"year": 2004, "value": 130}


def test_cases_cover_different_transformation_directions_and_unavailable_basis() -> None:
    selected = cases()
    assert selected["normalized_to_original"]["definition"]["rule"] == "original = value * factor"
    assert selected["already_original"]["definition"]["basis"] == "original physical reading"
    assert selected["requested_displayed"]["expected"] == "2008"
    assert selected["unknown_basis"]["expected"] == "INCOMPLETE"
    # Fixtures and the generic candidate contract contain no benchmark-specific facts.
    all_text = repr(selected) + CONTRACT
    for forbidden in ("Apple", "Google Finance", "1987", "2018", "224", "GAIA"):
        assert forbidden not in all_text


def test_production_retains_source_basis_principles_after_cleanup(tmp_path: Path) -> None:
    snapshot = InstructionAssembler().assemble(tmp_path)
    assert snapshot.sources[0].version == "system-v23"
    for principle in (
        "definitions, units, adjustments, scope, and conversion rules",
        "do not guess a factor or apply it outside its stated scope",
        "If the basis cannot be verified, report the limitation",
        "without treating an unverified answer as an established search premise",
        "check contrary evidence",
    ):
        assert principle in snapshot.text
