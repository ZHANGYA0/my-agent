from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from my_agent.context.instructions import InstructionAssembler
from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.builtin.web_batch import WebBatchCheckTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError, _public_error_summary
from my_agent.tools.external_protocol import WebFetchResult
from my_agent.tools.failures import PublicToolError, ToolFailureCode, http_failure
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


def test_core_prompt_has_bounded_page_policy_and_two_recovery_paths(tmp_path: Path) -> None:
    text = InstructionAssembler().assemble(tmp_path).text
    assert "normally request 500 records per page" in text
    assert "never request more than 2000" in text
    assert "These are source record counts" in text
    assert "honor a smaller service limit" in text
    assert "Distinguish source truncation from model-context delivery pagination" in text
    assert "reduce its page size" in text
    assert "read or search that saved result" in text


@pytest.mark.asyncio
async def test_large_source_page_errors_then_smaller_pages_are_complete(tmp_path: Path) -> None:
    requested: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        count = int(request.url.params["per_page"])
        requested.append(count)
        return httpx.Response(200, json={"rows": ["long-data" * 5] * count})

    tool = WebFetchTool(
        HttpxWebClient(
            allow_private_networks=True,
            allowed_domains=("test.local",),
            transport=httpx.MockTransport(handler),
        )
    )
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    with pytest.raises(ToolExecutionError) as error:
        await executor.execute(
            ToolCall(
                call_id="large",
                name="web_fetch",
                arguments={
                    "url": "https://test.local/data?per_page=2000",
                    "max_bytes": 30000,
                },
            ),
            context,
        )
    summary = error.value.public_summary
    assert "source_response_truncated" in summary
    assert "reduce" in summary and "normally 500 records" in summary
    assert "not local display pagination" in summary
    assert "not captured" in summary
    result = json.loads(
        await executor.execute(
            ToolCall(
                call_id="smaller",
                name="web_fetch",
                arguments={
                    "url": "https://test.local/data?per_page=500",
                    "max_bytes": 30000,
                },
            ),
            context,
        )
    )
    assert not result["truncated"]
    assert len(json.loads(result["body"])["rows"]) == 500
    assert requested == [2000, 500]


@pytest.mark.parametrize(
    "code",
    [
        ToolFailureCode.RESPONSE_TOO_LARGE,
        ToolFailureCode.SOURCE_RESPONSE_TRUNCATED,
        ToolFailureCode.DOWNLOAD_BYTE_LIMIT,
    ],
)
def test_size_errors_follow_current_page_policy(code: ToolFailureCode) -> None:
    summary = PublicToolError(code).public_summary
    assert "normally 500 records" in summary
    assert "2000" in summary
    assert "normally 200 records" not in summary


def test_http_413_is_size_error_with_next_action_not_generic_rejection() -> None:
    error = http_failure(413)
    assert error.code == ToolFailureCode.RESPONSE_TOO_LARGE
    assert "reduce" in error.public_summary and "page" in error.public_summary


@pytest.mark.asyncio
async def test_web_fetch_413_surfaces_actionable_failure(tmp_path: Path) -> None:
    tool = WebFetchTool(
        HttpxWebClient(
            allow_private_networks=True,
            allowed_domains=("test.local",),
            transport=httpx.MockTransport(lambda request: httpx.Response(413, text="PRIVATE")),
        )
    )
    with pytest.raises(Exception) as error:
        await tool.execute(
            {"url": "https://test.local/data"},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert getattr(error.value, "code", None) == ToolFailureCode.RESPONSE_TOO_LARGE
    assert "PRIVATE" not in str(error.value)
    assert "reduce" in str(error.value)


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("PRIVATE"),
        TimeoutError("PRIVATE"),
        FileNotFoundError("PRIVATE"),
        PermissionError("PRIVATE"),
        IsADirectoryError("PRIVATE"),
        NotADirectoryError("PRIVATE"),
        OSError("PRIVATE"),
    ],
)
def test_fallback_errors_have_safe_failure_facts(error: Exception) -> None:
    summary = _public_error_summary(error)
    assert "PRIVATE" not in summary
    assert summary
    assert "Do not infer" not in summary
    assert "avoid unchanged retries" not in summary
    if isinstance(error, (TimeoutError, RuntimeError)):
        assert "Side effects may already have occurred" in summary


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["truncated", "rejected", "exception"])
async def test_batch_failed_capture_is_not_negative_evidence(tmp_path: Path, mode: str) -> None:
    class Client:
        async def fetch(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            if mode == "exception":
                raise RuntimeError("PRIVATE")
            return WebFetchResult(
                url=url,
                status_code=413 if mode == "rejected" else 200,
                content_type="text/plain",
                body="partial body",
                truncated=mode == "truncated",
            )

    result = await WebBatchCheckTool(Client()).execute(
        {"urls": ["https://test.local/data"], "needles": ["missing"]},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert result["summary"]["failed"] == 1
    assert result["summary"]["successful"] == 0
    assert result["summary"]["unmatched"] == 0
    assert result["request_coverage"] == "unavailable"
    assert "excluded from match and unmatched counts" in result["guidance"]
    assert "unknown" not in result["guidance"]
    assert result["summary"]["failures_by_error"]
    if mode != "exception":
        assert result["summary"]["status_codes"] == {"413" if mode == "rejected" else "200": 1}
    row = result["results"][0]
    assert row["error"] is not None
    assert "PRIVATE" not in row["guidance"]
    if mode != "exception":
        assert "reduce" in row["guidance"].lower()
    else:
        assert row["error"] == "RuntimeError"


@pytest.mark.asyncio
async def test_mixed_batch_preserves_unknowns_without_hiding_error_statuses(tmp_path: Path) -> None:
    class Client:
        async def fetch(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            return WebFetchResult(
                url=url,
                status_code=404 if url.endswith("failed") else 200,
                content_type="text/plain",
                body="matched",
            )

    result = await WebBatchCheckTool(Client()).execute(
        {
            "urls": ["https://test.local/matched", "https://test.local/failed"],
            "needles": ["matched"],
        },
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert result["request_coverage"] == "partial"
    assert result["summary"]["matched_any"] == 1
    assert result["summary"]["unmatched"] == 0
    assert result["summary"]["status_codes"] == {"200": 1, "404": 1}
    assert result["summary"]["failures_by_error"] == {"request_rejected": 1}
    assert "excluded from match and unmatched counts" in result["guidance"]
    assert result["results"][1]["source_response"]["excerpt"] == "matched"


@pytest.mark.asyncio
async def test_successful_empty_literal_check_is_not_promoted_to_semantic_absence(
    tmp_path: Path,
) -> None:
    class Client:
        async def fetch(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            return WebFetchResult(
                url=url,
                status_code=200,
                content_type="text/html",
                body="No selected string on this particular page",
            )

    result = await WebBatchCheckTool(Client()).execute(
        {
            "urls": ["https://test.local/page"],
            "needles": ["scarlet"],
        },
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert result["request_coverage"] == "complete"
    assert result["summary"]["unmatched"] == 1
    assert result["summary"]["failures_by_error"] == {}
    assert "literal strings" in result["guidance"]
    assert "semantic availability" not in result["guidance"]


@pytest.mark.asyncio
async def test_large_batch_keeps_failure_guidance_in_first_model_delivery(tmp_path: Path) -> None:
    class Client:
        async def fetch(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            return WebFetchResult(
                url=url, status_code=404, content_type="text/plain", body="not found"
            )

    tool = WebBatchCheckTool(Client())
    run_id = uuid4()
    output = await DefaultToolExecutor(ToolRegistry([tool])).execute(
        ToolCall(
            call_id="many-failures",
            name=tool.spec.name,
            arguments={
                "urls": [f"https://test.local/document/{number}" for number in range(100)],
                "needles": ["riverstone"],
            },
        ),
        ToolExecutionContext(run_id=run_id, workspace=tmp_path),
    )
    assert len(json.loads(output)["results"]) == 100
    projected = project_tool_result(
        ModelInputItem.tool_result("many-failures", tool.spec.name, output), run_id, tool.spec
    )
    first = decode_tool_result(projected.content or "{}")
    assert first["delivery_status"] == "partial"
    assert first["recoverable"] is True
    assert first["has_more"] is True and first["next_cursor"]
    assert "excluded from match and unmatched counts" in first["content"]
    assert "failures_by_error" in first["content"]
    assert "request_coverage" in first["content"]
