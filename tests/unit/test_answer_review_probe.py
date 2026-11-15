import json

from my_agent.domain.models import ModelInputItem, ToolCall
from scripts.probe_answer_review import compact_evidence


def test_review_keeps_calculation_and_invocation_but_not_model_guesses() -> None:
    call = ModelInputItem.tool_call(
        ToolCall(
            call_id="calc",
            name="calculate",
            arguments={"expression": "2+3"},
        )
    )
    result = ModelInputItem.tool_result("calc", "calculate", '{"result":"5"}')
    items = [
        ModelInputItem.message("user", "Count blue objects"),
        ModelInputItem.message("assistant", "My early guess is 7"),
        ModelInputItem.reasoning("private reasoning"),
        call,
        result,
    ]
    evidence = compact_evidence(items)
    assert evidence == [call, result]


def test_review_marks_document_omission_without_removing_metadata() -> None:
    call = ModelInputItem.tool_call(
        ToolCall(
            call_id="pdf",
            name="inspect_file",
            arguments={"path": "catalog.pdf"},
        )
    )
    result = ModelInputItem.tool_result(
        "pdf",
        "inspect_file",
        json.dumps(
            {
                "path": "catalog.pdf",
                "metadata": {"page_count": 86},
                "content": "begin" + "x" * 5000 + "end",
            }
        ),
    )
    evidence = compact_evidence([call, result])
    parsed = json.loads(evidence[-1].content or "")
    assert parsed["metadata"]["page_count"] == 86
    assert parsed["content"].startswith("begin") and parsed["content"].endswith("end")
    assert parsed["diagnostic_content_omitted"] is True


def test_review_keeps_zero_match_search_and_coverage_unchanged() -> None:
    call = ModelInputItem.tool_call(
        ToolCall(
            call_id="search",
            name="search_workspace_text",
            arguments={"path": "catalog.pdf", "query": "blue"},
        )
    )
    result = ModelInputItem.tool_result(
        "search",
        "search_workspace_text",
        json.dumps(
            {
                "matches": [],
                "scanned_pages": 86,
                "truncated": False,
            }
        ),
    )
    assert compact_evidence([call, result]) == [call, result]


def test_review_keeps_plain_file_metadata_with_exact_invocation() -> None:
    call = ModelInputItem.tool_call(
        ToolCall(
            call_id="metric",
            name="read_text_file",
            arguments={"path": "metric.json"},
        )
    )
    result = ModelInputItem.tool_result(
        "metric",
        "read_text_file",
        json.dumps(
            {
                "id": "example",
                "name": "Rate (% of denominator A)",
            }
        ),
    )
    assert compact_evidence([call, result]) == [call, result]


def test_review_web_opt_in_preserves_exact_read_and_paging_evidence() -> None:
    call = ModelInputItem.tool_call(
        ToolCall(
            call_id="read",
            name="web_fetch",
            arguments={"url": "https://example.org/table"},
        )
    )
    result = ModelInputItem.tool_result(
        "read",
        "web_fetch",
        json.dumps(
            {
                "content": "Name | metric A | metric B",
                "has_more": True,
                "next_cursor": "opaque",
            }
        ),
    )
    assert compact_evidence([call, result]) == []
    assert compact_evidence([call, result], include_web_evidence=True) == [call, result]


def test_review_web_opt_in_does_not_invent_missing_call_or_hide_large_omission() -> None:
    call = ModelInputItem.tool_call(
        ToolCall(
            call_id="page",
            name="tool_result_read",
            arguments={"ref": "tool-result://fixture"},
        )
    )
    result = ModelInputItem.tool_result("page", "tool_result_read", "x" * 20_000)
    assert compact_evidence([result], include_web_evidence=True) == []
    evidence = compact_evidence([call, result], include_web_evidence=True)
    marker = json.loads(evidence[-1].content or "")
    assert marker["diagnostic_omitted"] is True
    assert marker["original_chars"] == 20_000
