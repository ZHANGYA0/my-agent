from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.tools.adapters import arquivo_search, exa_contents
from my_agent.tools.builtin.archive import WebArchiveSearchTool
from my_agent.tools.builtin.exa_contents import ExaContentsTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError, _public_error_summary
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore
from my_agent.tools.retrieval_feedback import (
    PublicRetrievalError,
    RetrievalService,
    RetrievalStage,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,stage",
    [
        (httpx.ConnectTimeout, "connection_setup_timeout"),
        (httpx.ReadTimeout, "response_read_timeout"),
        (httpx.WriteTimeout, "transport_timeout"),
        (httpx.ConnectError, "transport_failure"),
    ],
)
async def test_archive_transport_attribution_reaches_executor(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: type[httpx.RequestError],
    stage: str,
) -> None:
    async def allow(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(arquivo_search, "validate_network_target", allow)

    def handler(request: httpx.Request) -> httpx.Response:
        raise failure("SECRET-CANNOT-BE-EXPOSED", request=request)

    tool = WebArchiveSearchTool(
        arquivo_search.ArquivoSearchClient(
            transport=httpx.MockTransport(handler),
        )
    )
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(call_id="archive", name="web_archive_search", arguments={"query": "catalog"}),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    summary = caught.value.public_summary
    assert "Service=Arquivo.pt" in summary and stage in summary
    assert "SECRET" not in summary
    assert "Do not infer" not in summary
    assert "Avoid unchanged retries" not in summary
    assert "not Wayback" in tool.spec.description


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tag,status,expected",
    [
        ("CRAWL_UNKNOWN_ERROR", 500, "provider_tag=CRAWL_UNKNOWN_ERROR"),
        ("CONTENT_NOT_CACHED", 404, "provider_tag=CONTENT_NOT_CACHED"),
        ("CRAWL_NOT_FOUND", 404, "provider_tag=CRAWL_NOT_FOUND"),
        ("SECRET-CANNOT-BE-EXPOSED", "SECRET", "provider_tag=unknown"),
        ({"secret": "SECRET"}, True, "provider_tag=unknown"),
    ],
)
async def test_exa_nested_status_details_are_safe_and_not_origin_status(
    monkeypatch: pytest.MonkeyPatch,
    tag: object,
    status: object,
    expected: str,
) -> None:
    async def allow(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(exa_contents, "validate_network_target", allow)
    target = "https://example.org/catalog"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "statuses": [
                    {
                        "id": target,
                        "status": "error",
                        "error": {
                            "tag": tag,
                            "httpStatusCode": status,
                            "message": "SECRET",
                        },
                    }
                ],
                "results": [],
            },
        )

    client = exa_contents.ExaContentsClient(
        "SECRET",
        allowed_domains=("*",),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(PublicRetrievalError) as caught:
        await client.extract(target, mode="text", timeout_seconds=1)
    caught.value.args = ("SECRET",)
    summary = _public_error_summary(caught.value)
    assert expected in summary and "Exa API HTTP 200" in summary
    assert "SECRET" not in summary
    assert caught.value.http_status is None
    if type(status) is int:
        assert f"httpStatusCode={status}" in summary
        assert "not a verified origin HTTP status" in summary
    if tag == "CRAWL_NOT_FOUND":
        assert "does not prove" not in summary
        assert "invent timestamps" not in summary
    assert caught.value.source_response is not None
    assert "[REDACTED]" in caught.value.source_response.excerpt


@pytest.mark.asyncio
async def test_extraction_facts_and_recovery_survive_large_result_preview(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def allow(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(exa_contents, "validate_network_target", allow)
    target = "https://example.org/archive/2022/catalog"
    content = "catalog item\n" * 30_000

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "statuses": [{"id": target, "status": "success", "source": "crawled"}],
                "results": [{"url": target, "text": content}],
            },
        )

    tool = ExaContentsTool(
        exa_contents.ExaContentsClient(
            "test-key",
            allowed_domains=("*",),
            transport=httpx.MockTransport(handler),
        )
    )
    executor = DefaultToolExecutor(
        ToolRegistry([tool]), result_store=LocalToolResultStore(tmp_path / "results")
    )
    output = await executor.execute(
        ToolCall(call_id="history", name="exa_contents", arguments={"url": target, "mode": "text"}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    preview = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result("history", "exa_contents", output), uuid4(), tool.spec
        ).content
        or "{}"
    )
    assert preview["total_characters"] == len(content)
    assert "does not verify historical capture time" in preview["coverage_guidance"]
    assert "tool_result_read/ref/cursor" in preview["coverage_guidance"]
    assert "may omit source content, navigation" in preview["coverage_guidance"]
    assert preview["source"] == "crawled"
    assert "do not substitute" not in preview["coverage_guidance"]
    assert preview["next_cursor"]


def test_connect_timeout_does_not_claim_specific_network_cause() -> None:
    error = PublicRetrievalError(RetrievalService.ARQUIVO, RetrievalStage.CONNECT_TIMEOUT)
    summary = _public_error_summary(error)
    assert "no HTTP response" in summary
    assert "stage=connection_setup_timeout" in summary
    assert "query encoding" not in summary


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,expected",
    [(403, 403), (200, 200), (True, None), ("SECRET", None), (999, None), (None, None)],
)
async def test_archive_capture_status_is_preserved_not_conflated_with_api_success(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status: object,
    expected: int | None,
) -> None:
    async def allow(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(arquivo_search, "validate_network_target", allow)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "response_items": [
                    {
                        "originalURL": "https://example.org/catalog",
                        "linkToArchive": "https://arquivo.pt/wayback/20220101000000/https://example.org/catalog",
                        "tstamp": "20220101000000",
                        "statusCode": status,
                    }
                ]
            },
        )

    tool = WebArchiveSearchTool(
        arquivo_search.ArquivoSearchClient(
            transport=httpx.MockTransport(handler),
        )
    )
    output = await DefaultToolExecutor(ToolRegistry([tool])).execute(
        ToolCall(call_id="status", name="web_archive_search", arguments={"query": "catalog"}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert decode_tool_result(output)["results"][0]["archived_http_status"] == expected
    assert "not the current archive API status" in tool.spec.description
