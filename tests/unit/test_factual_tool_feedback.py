"""Feedback cleanup preserves source data, state and recovery, not reasoning advice."""

from __future__ import annotations

from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest

from my_agent.tools.builtin.web_batch import WebBatchCheckTool
from my_agent.tools.external_protocol import WebClient, WebFetchResult
from my_agent.tools.failures import PublicToolError, ToolFailureCode, http_failure
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.result_paging import ResultView, read_page, result_fits


@pytest.mark.parametrize(
    "body",
    [
        "This submission was withdrawn.",
        "No document for this ID.",
        "PS Unavailable: pre-1996 submission which cannot be processed.",
        "Source-to-PDF conversion failed; retryAfter=60.",
    ],
)
def test_same_http_status_preserves_different_source_errors_without_guessing(body: str) -> None:
    error = http_failure(404, body=body, content_type="text/plain", allow_source_details=True)
    assert "HTTP 404" in error.public_summary
    assert "parameters" not in error.public_summary
    assert "does not prove" not in error.public_summary
    assert error.source_response is not None
    assert error.source_response.excerpt == body
    assert not error.source_response.truncated


@pytest.mark.asyncio
async def test_batch_failure_does_not_hide_original_or_include_failed_hit(tmp_path: Path) -> None:
    body = "<html>Needle: source conversion failed\nrequest-id=public-123</html>"

    class Client:
        async def fetch(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            return WebFetchResult(url=url, status_code=404, content_type="text/html", body=body)

    result = await WebBatchCheckTool(Client()).execute(
        {"urls": ["https://example.org/document"], "needles": ["Needle"]},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert result["summary"]["failed"] == 1
    assert result["summary"]["matched_any"] == result["summary"]["unmatched"] == 0
    row = result["results"][0]
    assert row["status_code"] == 404
    assert row["source_response"]["excerpt"] == body
    assert row["matches"] == []


def test_partial_single_line_roundtrip_and_eof_report_only_saved_view_state() -> None:
    text = "line-one\n" + "中文🙂" * 2500 + "\nlast-line"
    view, ref = ResultView.from_text(text), "tool-event://fixture"
    fits = result_fits("tool_result_read", max_bytes=4096)
    page = read_page(view, ref, fits, limit=2000)
    chunks: list[str] = []
    cursors: set[str] = set()
    while True:
        assert fits(page)
        chunks.append(page["content"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            assert "End of the saved result view" in page["guidance"]
            assert "Partial view" not in page["guidance"]
            break
        cursor = page["next_cursor"]
        assert cursor and cursor not in cursors
        cursors.add(cursor)
        assert "cursor=next_cursor" in page["guidance"]
        assert "not source/API pagination" in page["guidance"]
        page = read_page(view, ref, fits, cursor=cursor, limit=2000)
    assert "".join(chunks) == text
    assert cursors


def test_browser_partial_effect_and_size_recovery_contracts_remain() -> None:
    browser = PublicToolError(ToolFailureCode.BROWSER_ACTION_FAILED).public_summary
    assert "may already have taken effect" in browser
    assert "new temporary browser profile" in browser
    source = PublicToolError(ToolFailureCode.SOURCE_RESPONSE_TRUNCATED).public_summary
    assert "not local display pagination" in source
    assert "cannot be recovered with tool_result_read" in source
    assert "normally 500 records" in source and "2000" in source
    download = PublicToolError(ToolFailureCode.DOWNLOAD_BYTE_LIMIT).public_summary
    assert "no file was written" in download


def test_batch_description_retains_its_actual_capability_boundary() -> None:
    description = WebBatchCheckTool(cast(WebClient, object())).spec.description
    assert "literal response-text hits, not file-availability checks" in description
    assert "Verify that the chosen text" not in description
    assert "do not prove" not in description
