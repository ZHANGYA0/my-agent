from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from my_agent.context.instructions import InstructionAssembler
from my_agent.evals.gaia import extract_final_answer
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.documents import ReadDocumentTool
from my_agent.tools.builtin.files import InspectFileTool
from my_agent.tools.builtin.pdf_pages import ViewPdfPageTool
from my_agent.tools.builtin.web_batch import WebBatchCheckTool
from my_agent.tools.external_protocol import BrowserBackend, WebClient
from scripts.run_gaia_eval import INSTRUCTIONS


@pytest.mark.parametrize(
    "principle",
    [
        "definitions, selection criteria, and requested output",
        "Use supplied evidence when it is sufficient for the requested task",
        "check for omitted or duplicated items",
        "Translation, normalization, or other changes explicitly requested",
        "revisit dependent conclusions when a selection changes",
        "Exploration may test multiple candidates or proceed in parallel",
        "do not assume finer-grained values are inherently more accurate",
        "normally request 500 records per page and never request more than 2000",
        "Missing source bytes cannot be recovered from a saved partial result",
        "source pages or regions for image verification",
        "source identity, reliability, scope, and coverage",
    ],
)
def test_cleanup_preserves_required_failure_boundaries(
    tmp_path: Path,
    principle: str,
) -> None:
    assert principle in InstructionAssembler().assemble(tmp_path).text


@pytest.mark.parametrize(
    "obsolete",
    [
        "If the user quotes a word to match",
        "For historical places",
        "group with the most matching titles",
        "Do not switch to the downstream lookup",
        "first write an explicit structured list of every observed entity",
        "five or more URLs",
        "calculate a ratio from the finest-grained",
    ],
)
def test_cleanup_does_not_restore_case_shaped_workflows(
    tmp_path: Path,
    obsolete: str,
) -> None:
    assert obsolete not in InstructionAssembler().assemble(tmp_path).text


def test_document_knowledge_is_available_on_tools_without_fixed_edition_recipe() -> None:
    for tool in (InspectFileTool(), ViewPdfPageTool(), ReadDocumentTool()):
        description = tool.spec.description
        assert "physical" in description.casefold()
        assert "printed" in description
        assert "first body page and last page" not in description
    assert "not rendered page numbers" in InspectFileTool().spec.description
    assert "author's layout" in ReadDocumentTool().spec.description
    assert "Image verification is required for PDF evidence" not in (
        ViewPdfPageTool().spec.description
    )


def test_batch_guidance_keeps_real_limits_without_inventing_minimum_batch_size() -> None:
    spec = WebBatchCheckTool(cast(WebClient, object())).spec
    assert "no minimum list size is required" in spec.description
    assert "aggregate summary" in spec.description
    assert "successful, untruncated responses only" in spec.description
    urls = spec.input_schema["properties"]["urls"]
    assert urls["minItems"] == 1 and urls["maxItems"] == 100


def test_browser_recovery_guidance_preserves_access_boundary() -> None:
    description = BrowserRenderTool(cast(BrowserBackend, object())).spec.description
    assert "client-rendering scaffolding" in description
    assert "Do not bypass CAPTCHAs or access controls" in description


def test_gaia_keeps_answer_marker_without_shortening_or_entity_constraints() -> None:
    assert "shortest correct answer" not in INSTRUCTIONS
    assert "For a named entity" not in INSTRUCTIONS
    assert "one commonly used name only" not in INSTRUCTIONS
    assert "FINAL ANSWER: [the answer]" in INSTRUCTIONS
    assert "read_image_text may help" in INSTRUCTIONS
    assert "For exact text in an image, use read_image_text" not in INSTRUCTIONS
    assert "FINAL ANSWER" in INSTRUCTIONS
    assert "do not search for GAIA question wording" in INSTRUCTIONS
    assert "include a unit only if the user explicitly asks" in INSTRUCTIONS


@pytest.mark.parametrize(
    "answer",
    [
        "Meet me beside the old fountain at six.",
        "The gate is closed. Use the entrance on the east side.",
        "Example genus species",
        "18 kg",
        "north, south, east",
    ],
)
def test_gaia_answer_marker_preserves_the_entire_delivered_answer(answer: str) -> None:
    assert extract_final_answer(f"A brief explanation.\nFINAL ANSWER: {answer}") == answer
