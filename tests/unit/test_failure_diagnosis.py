import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pypdf import PdfWriter

from my_agent.models.providers.volcengine import VolcengineResponsesProvider
from scripts.diagnose_gaia_failure import (
    document_boundaries,
    generate_report,
    image_inventory,
    make_request,
)


def _payload() -> dict:
    return {
        "model": "deepseek-v4.1-flash",
        "request": {
            "instructions": "Original instructions",
            "items": [
                {"kind": "message", "role": "user", "content": "Count only blue objects."},
                {
                    "kind": "tool_call",
                    "call_id": "a",
                    "name": "analyze_image",
                    "arguments": {"path": "board.png"},
                },
                {
                    "kind": "tool_result",
                    "call_id": "a",
                    "name": "analyze_image",
                    "content": "Two blue objects.",
                },
                {
                    "kind": "tool_call",
                    "call_id": "b",
                    "name": "calculate",
                    "arguments": {"expression": "1+1"},
                },
                {"kind": "tool_result", "call_id": "b", "name": "calculate", "content": "2"},
            ],
        },
    }


def test_observer_ablation_removes_only_the_complete_pair() -> None:
    source = _payload()
    before = json.dumps(source)
    request = make_request(source, "without_observer", 4096, "none")
    assert [item.name for item in request.items] == [None, "calculate", "calculate"]
    assert request.items[0].content == "Count only blue objects."
    assert json.dumps(source) == before
    assert request.tools == [] and request.tool_choice == "none"


def test_review_preserves_evidence_and_does_not_include_a_reference_answer() -> None:
    original = make_request(_payload(), "history", 4096, "none")
    review = make_request(_payload(), "coverage_review", 4096, "none")
    assert original.items == review.items
    assert original.max_output_tokens == review.max_output_tokens
    assert "coverage" in review.instructions and "evidence_conflicts" in review.instructions
    assert "standard answer" not in review.instructions
    assert "Original instructions" in review.instructions
    assert (
        "Original instructions"
        not in make_request(_payload(), "base_instructions", 4096, "none").instructions
    )


def test_image_inventory_checks_actual_bytes_not_reference_presence(tmp_path: Path) -> None:
    path = tmp_path / "sample.png"
    path.write_bytes(b"synthetic image bytes")
    payload = _payload()
    payload["request"]["items"].append(
        {
            "kind": "tool_result",
            "name": "view_image",
            "call_id": "image",
            "content": json.dumps(
                {
                    "image_input": {
                        "source_path": str(path),
                        "sha256": "incorrect",
                        "region": None,
                    }
                }
            ),
        }
    )
    report = image_inventory(make_request(payload, "history", 4096, "none"))
    assert report[0]["actual_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert report[0]["actual_sha256"] != report[0]["expected_sha256"]


def test_terminal_user_copies_only_original_requirements_not_tool_claims() -> None:
    request = make_request(_payload(), "history", 4096, "minimal", terminal_user=True)
    assert request.items[-1].role == "user"
    assert "Count only blue objects." in (request.items[-1].content or "")
    assert "Two blue objects." not in (request.items[-1].content or "")


def test_file_evidence_is_a_tool_class_ablation_not_answer_selection() -> None:
    payload = _payload()
    payload["request"]["items"].extend(
        [
            {
                "kind": "tool_call",
                "name": "web_search",
                "call_id": "search",
                "arguments": {"query": "exhibition"},
            },
            {
                "kind": "tool_result",
                "name": "web_search",
                "call_id": "search",
                "content": "unrelated archived page",
            },
            {"kind": "message", "role": "assistant", "content": "My early guess is 7."},
        ]
    )
    request = make_request(payload, "file_evidence", 4096, "minimal")
    assert len(request.items) == 5
    assert {item.call_id for item in request.items} == {None, "a", "b"}
    assert request.items[0].content == "Count only blue objects."


@pytest.mark.asyncio
async def test_boundaries_probe_only_previously_inspected_files(tmp_path: Path) -> None:
    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=100, height=100)
    with (tmp_path / "catalog.pdf").open("wb") as stream:
        writer.write(stream)
    payload = _payload()
    payload["request"]["items"].append(
        {
            "kind": "tool_call",
            "call_id": "pdf",
            "name": "inspect_file",
            "arguments": {"path": "catalog.pdf", "start": 2, "limit": 1},
        }
    )
    request = make_request(payload, "document_boundaries", 4096, "minimal")
    items = await document_boundaries(request, tmp_path)
    calls = [item for item in items if item.kind == "tool_call"]
    assert [item.arguments["start"] for item in calls if item.arguments] == [1, 3]
    results = [json.loads(item.content or "") for item in items if item.kind == "tool_result"]
    assert all(result["path"] == "catalog.pdf" for result in results)
    assert all(result["metadata"]["page_count"] == 3 for result in results)


@pytest.mark.asyncio
async def test_incomplete_call_keeps_usage_but_never_private_reasoning() -> None:
    class IncompleteResponse:
        status = "incomplete"
        incomplete_details = SimpleNamespace(reason="max_output_tokens")

        @staticmethod
        def model_dump() -> dict:
            return {
                "id": "test-response",
                "status": "incomplete",
                "usage": {"input_tokens": 100, "output_tokens": 4096, "total_tokens": 4196},
                "output": [{"type": "reasoning", "text": "do not retain"}],
            }

    client = SimpleNamespace(
        responses=SimpleNamespace(create=AsyncMock(return_value=IncompleteResponse()))
    )
    provider = VolcengineResponsesProvider("unused", client=client)
    report = await generate_report(
        provider, client, make_request(_payload(), "history", 4096, "minimal"), 10
    )
    assert report["status"] == "failed"
    assert report["error_type"] == "ModelResponseIncompleteError"
    assert report["incomplete_reason"] == "max_output_tokens"
    assert report["usage"]["output_tokens"] == 4096
    assert "do not retain" not in json.dumps(report)
    assert report["response_id"] == "test-response"
