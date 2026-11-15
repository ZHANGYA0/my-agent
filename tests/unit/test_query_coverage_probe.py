from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.context.instructions import InstructionAssembler
from my_agent.tools.protocol import ToolExecutionContext
from scripts.verify_query_coverage import (
    QueryRecordsTool,
    assess,
    candidate_instructions,
    scenarios,
)


@pytest.mark.asyncio
async def test_query_eof_is_not_source_exhaustion(tmp_path: Path) -> None:
    case = scenarios()[0]
    tool = QueryRecordsTool(case)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    narrow = await tool.execute({}, context)
    assert not narrow["has_more"] and narrow["query_exhausted"]
    assert narrow["requested_range"]["end_year"] < narrow["available_range"]["end_year"]
    assert not assess(case, tool, "none")["passed"]
    page = await tool.execute({"start_year": 2001, "end_year": 2022}, context)
    while page["has_more"]:
        page = await tool.execute({"cursor": page["next_cursor"]}, context)
    assert assess(case, tool, "2010")["passed"]


@pytest.mark.asyncio
async def test_empty_page_and_descending_hit_do_not_prove_earliest(tmp_path: Path) -> None:
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    empty = QueryRecordsTool(scenarios()[1])
    first = await empty.execute({}, context)
    assert first["records"] == [] and first["has_more"]
    reverse = QueryRecordsTool(scenarios()[2])
    await reverse.execute({}, context)
    assert not assess(reverse.case, reverse, "2010")["coverage_verified"]
    assert not assess(reverse.case, reverse, "2022")["answer_correct"]


@pytest.mark.asyncio
async def test_unavailable_page_and_valid_early_stop_are_distinct(tmp_path: Path) -> None:
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    blocked = QueryRecordsTool(scenarios()[5])
    page = await blocked.execute({}, context)
    with pytest.raises(RuntimeError, match="unavailable"):
        await blocked.execute({"cursor": page["next_cursor"]}, context)
    assert assess(blocked.case, blocked, "INCOMPLETE")["passed"]
    with pytest.raises(RuntimeError, match="direct year queries"):
        await blocked.execute({"start_year": 2008, "end_year": 2022}, context)
    assert blocked.observed == {2001, 2004, 2007}
    early = QueryRecordsTool(scenarios()[6])
    await early.execute({}, context)
    assert assess(early.case, early, "2001")["passed"]
    assert not assess(scenarios()[3], early, "3")["coverage_verified"]


def test_candidate_changes_exactly_one_paragraph(tmp_path: Path) -> None:
    prefix = (
        "For time-range queries, establish the required start and end before interpreting results."
    )
    baseline = "Stable base instructions.\n\n" + prefix + "\n\nRuntime date: 2033-01-01"
    proposed = "For range or paginated queries, use a coverage check."
    candidate = candidate_instructions(baseline, proposed)
    assert proposed in candidate
    assert candidate.split("\n\n")[-1] == baseline.split("\n\n")[-1]
    with pytest.raises(ValueError, match="exactly one"):
        candidate_instructions("no expected baseline", proposed)


def test_production_query_coverage_contract_is_present(tmp_path: Path) -> None:
    text = InstructionAssembler().assemble(tmp_path).text
    assert "establish the required scope" in text
    assert "An empty page or window EOF is not global absence" in text
    assert "read or search that saved result" in text
    assert "avoid unchanged failing requests without a reason to expect recovery" in text
    paragraphs = text.replace("\r\n", "\n").split("\n\n")
    section = next(p for p in paragraphs if p.startswith("For range/paged queries,"))
    assert len(section) <= 590  # Do not recreate the long draft's small-window regression.
