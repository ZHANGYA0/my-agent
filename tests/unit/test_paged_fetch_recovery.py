from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from my_agent.context.instructions import InstructionAssembler
from my_agent.domain.models import ToolCall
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
    assert "never request more than 2000 records per page" in text
    assert "honor a smaller service limit" in text
    assert "Local display pagination is not source truncation" in text
    assert "reduce the source page size" in text


@pytest.mark.asyncio
async def test_large_source_page_errors_then_smaller_pages_are_complete(tmp_path: Path) -> None:
    requested: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        count = int(request.url.params["per_page"])
        requested.append(count)
        return httpx.Response(200, json={"rows": ["long-data" * 5] * count})

    tool = WebFetchTool(HttpxWebClient(
        allow_private_networks=True, allowed_domains=("test.local",),
        transport=httpx.MockTransport(handler),
    ))
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    with pytest.raises(ToolExecutionError) as error:
        await executor.execute(ToolCall(call_id="large", name="web_fetch", arguments={
            "url": "https://test.local/data?per_page=2000", "max_bytes": 30000,
        }), context)
    summary = error.value.public_summary
    assert "source_response_truncated" in summary
    assert "reduce" in summary and "normally 500 records" in summary
    assert "not local display pagination" in summary
    assert "not captured" in summary
    result = json.loads(await executor.execute(ToolCall(
        call_id="smaller", name="web_fetch", arguments={
            "url": "https://test.local/data?per_page=500", "max_bytes": 30000,
        },
    ), context))
    assert not result["truncated"]
    assert len(json.loads(result["body"])["rows"]) == 500
    assert requested == [2000, 500]


@pytest.mark.parametrize("code", [
    ToolFailureCode.RESPONSE_TOO_LARGE,
    ToolFailureCode.SOURCE_RESPONSE_TRUNCATED,
    ToolFailureCode.DOWNLOAD_BYTE_LIMIT,
])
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
    tool = WebFetchTool(HttpxWebClient(
        allow_private_networks=True, allowed_domains=("test.local",),
        transport=httpx.MockTransport(lambda request: httpx.Response(413, text="PRIVATE")),
    ))
    with pytest.raises(Exception) as error:
        await tool.execute(
            {"url": "https://test.local/data"},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert getattr(error.value, "code", None) == ToolFailureCode.RESPONSE_TOO_LARGE
    assert "PRIVATE" not in str(error.value)
    assert "reduce" in str(error.value)


@pytest.mark.parametrize("error", [
    RuntimeError("PRIVATE"), TimeoutError("PRIVATE"), FileNotFoundError("PRIVATE"),
    PermissionError("PRIVATE"), IsADirectoryError("PRIVATE"), NotADirectoryError("PRIVATE"),
    OSError("PRIVATE"),
])
def test_fallback_errors_have_safe_recovery_guidance(error: Exception) -> None:
    summary = _public_error_summary(error)
    assert "PRIVATE" not in summary
    assert any(word in summary.lower() for word in ["check", "inspect", "use", "report"])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["truncated", "rejected", "exception"])
async def test_batch_failed_capture_is_not_negative_evidence(tmp_path: Path, mode: str) -> None:
    class Client:
        async def fetch(
            self, url: str, *, timeout_seconds: float, max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            if mode == "exception":
                raise RuntimeError("PRIVATE")
            return WebFetchResult(
                url=url, status_code=413 if mode == "rejected" else 200,
                content_type="text/plain", body="partial body",
                truncated=mode == "truncated",
            )

    result = await WebBatchCheckTool(Client()).execute(
        {"urls": ["https://test.local/data"], "needles": ["missing"]},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert result["summary"]["failed"] == 1
    assert result["summary"]["successful"] == 0
    assert result["summary"]["unmatched"] == 0
    row = result["results"][0]
    assert row["error"] is not None
    assert "PRIVATE" not in row["guidance"]
    assert any(word in row["guidance"].lower() for word in ["reduce", "smaller"])
