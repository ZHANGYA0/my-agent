from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from my_agent.artifacts.local import LocalArtifactStore
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import (
    ModelRequest,
    ModelResponse,
    SourceReference,
    SourceReferenceKind,
    ToolCall,
    ToolSpec,
)
from my_agent.policy.protocol import PolicyDecision, PolicyOutcome
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.sources.models import SourceStatus
from my_agent.sources.service import SourceService
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.adapters.searxng_search import SearxngSearchClient
from my_agent.tools.builtin.download import WebDownloadTool
from my_agent.tools.builtin.search import WebSearchTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import WebDownloadResult, WebSearchHit, WebSearchResult
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class _AllowPolicy:
    async def evaluate(
        self, spec: ToolSpec, call: ToolCall, context: ToolExecutionContext
    ) -> PolicyDecision:
        del spec, call, context
        return PolicyDecision(outcome=PolicyOutcome.ALLOW, reason="controlled test")


async def test_searxng_adapter_returns_bounded_sanitized_http_results() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["q"] == "agent source"
        assert request.url.params["format"] == "json"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "<b>Primary</b> source",
                        "url": "https://source.example/one",
                        "content": "Approved &amp; current",
                    },
                    {
                        "title": "Unsafe",
                        "url": "file:///private.txt",
                        "content": "ignored",
                    },
                    {
                        "title": "Second",
                        "url": "https://source.example/two",
                        "content": "Older proposal",
                    },
                ]
            },
        )

    client = SearxngSearchClient(
        "https://search.example/search",
        allow_private_networks=True,
        allowed_domains=("search.example",),
        transport=httpx.MockTransport(handler),
    )
    result = await client.search("agent source", max_results=2, language="en", timeout_seconds=5)

    assert [item.url for item in result.results] == [
        "https://source.example/one",
        "https://source.example/two",
    ]
    assert result.results[0].title == "Primary source"
    assert result.results[0].snippet == "Approved & current"


async def test_search_tool_exposes_sources_without_coupling_runtime_to_tool_name(
    tmp_path: Path,
) -> None:
    class SearchClient:
        async def search(
            self,
            query: str,
            *,
            max_results: int,
            language: str | None,
            timeout_seconds: float,
        ) -> WebSearchResult:
            del max_results, language, timeout_seconds
            return WebSearchResult(
                query=query,
                results=[
                    WebSearchHit(
                        title="Result",
                        url="https://source.example/result",
                        snippet="Evidence",
                    )
                ],
            )

    tool = WebSearchTool(SearchClient())
    registry = ToolRegistry([tool])
    outcome = await DefaultToolExecutor(registry).execute_with_artifacts(
        ToolCall(call_id="search-1", name="web_search", arguments={"query": "evidence"}),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert tool.spec.resource_scopes == ["network:http:read"]
    assert len(outcome.sources) == 1
    assert outcome.sources[0].kind == SourceReferenceKind.SEARCH_RESULT
    assert outcome.sources[0].rank == 1


async def test_web_download_stays_in_workspace_and_becomes_an_artifact(tmp_path: Path) -> None:
    class Downloader:
        async def download(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
        ) -> WebDownloadResult:
            del timeout_seconds, max_bytes
            return WebDownloadResult(
                url=url,
                status_code=200,
                content_type="application/pdf",
                content=b"%PDF-controlled",
            )

    tool = WebDownloadTool(Downloader())
    registry = ToolRegistry([tool])
    executor = DefaultToolExecutor(
        registry,
        artifact_store=LocalArtifactStore(tmp_path / "blobs"),
    )
    outcome = await executor.execute_with_artifacts(
        ToolCall(
            call_id="download-1",
            name="web_download",
            arguments={"url": "https://source.example/report.pdf", "path": "sources/report.pdf"},
        ),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert (tmp_path / "sources/report.pdf").read_bytes() == b"%PDF-controlled"
    assert len(outcome.artifacts) == 1
    assert outcome.artifacts[0].filename == "report.pdf"
    assert outcome.sources[0].url == "https://source.example/report.pdf"
    with pytest.raises(FileExistsError, match="already exists"):
        await tool.execute(
            {"url": "https://source.example/report.pdf", "path": "sources/report.pdf"},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert (tmp_path / "sources/report.pdf").read_bytes() == b"%PDF-controlled"
    with pytest.raises(ValueError, match="relative"):
        await tool.execute(
            {"url": "https://source.example/report.pdf", "path": str(tmp_path / "absolute.pdf")},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    with pytest.raises(PermissionError, match="escapes"):
        await tool.execute(
            {"url": "https://source.example/report.pdf", "path": "../outside.pdf"},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )

    class OversizedDownloader:
        async def download(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
        ) -> WebDownloadResult:
            del timeout_seconds, max_bytes
            return WebDownloadResult(
                url=url,
                status_code=200,
                content_type="application/octet-stream",
                content=b"partial",
                truncated=True,
            )

    oversized = WebDownloadTool(OversizedDownloader())
    with pytest.raises(ValueError, match="no file was written"):
        await oversized.execute(
            {"url": "https://source.example/large", "path": "sources/partial.bin"},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert not (tmp_path / "sources/partial.bin").exists()


async def test_runtime_promotes_tool_sources_to_append_only_events(tmp_path: Path) -> None:
    class SearchClient:
        async def search(
            self,
            query: str,
            *,
            max_results: int,
            language: str | None,
            timeout_seconds: float,
        ) -> WebSearchResult:
            del max_results, language, timeout_seconds
            return WebSearchResult(
                query=query,
                results=[
                    WebSearchHit(
                        title="Canonical",
                        url="https://source.example/canonical",
                        snippet="Approved evidence",
                    )
                ],
            )

    class Provider:
        name = "source-test"

        def __init__(self) -> None:
            self.responses = [
                ModelResponse(
                    tool_calls=[
                        ToolCall(
                            call_id="search-1",
                            name="web_search",
                            arguments={"query": "canonical source"},
                        )
                    ]
                ),
                ModelResponse(final_text="done"),
            ]

        async def generate(self, request: ModelRequest) -> ModelResponse:
            del request
            return self.responses.pop(0)

    search = WebSearchTool(SearchClient())
    registry = ToolRegistry([search])
    runtime = AgentLoop(
        provider=Provider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=_AllowPolicy(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
    )

    events = [event async for event in runtime.start("research", model="test", instructions="safe")]

    source = next(event for event in events if event.type == EventType.SOURCE_DISCOVERED)
    assert source.payload["url"] == "https://source.example/canonical"
    assert source.payload["rank"] == 1
    assert events.index(source) < next(
        index for index, event in enumerate(events) if event.type == EventType.TOOL_COMPLETED
    )


async def test_source_projection_rebuilds_success_and_safe_failure_from_events() -> None:
    store = InMemoryEventStore()
    run_id = uuid4()
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "research", "model": "test", "instructions": "safe"},
        conversation_id=run_id,
    )
    discovered_reference = SourceReference(
        kind=SourceReferenceKind.SEARCH_RESULT,
        url="https://source.example/article",
        title="Article",
        snippet="Visible evidence",
        rank=1,
    )
    source_payload: dict[str, Any] = {
        "source_id": discovered_reference.source_id,
        "tool": "web_search",
        "call_id": "search-1",
        "kind": "search_result",
        "url": discovered_reference.url,
        "title": "Article",
        "snippet": "Visible evidence",
        "rank": 1,
        "status_code": None,
    }
    await store.append(run_id, EventType.SOURCE_DISCOVERED, source_payload)
    await store.append(
        run_id,
        EventType.SOURCE_READ,
        {
            **source_payload,
            "tool": "web_fetch",
            "call_id": "fetch-1",
            "kind": "page_read",
            "title": None,
            "snippet": None,
            "rank": None,
            "status_code": 200,
        },
    )
    await store.append(
        run_id,
        EventType.TOOL_FAILED,
        {
            "call": {
                "call_id": "fetch-2",
                "name": "web_fetch",
                "arguments": {"url": "https://source.example/unavailable"},
            },
            "output": "TimeoutError: PRIVATE RESPONSE BODY",
        },
    )

    sources = await SourceService(store).list(run_id)

    assert [(item.url, item.status) for item in sources] == [
        ("https://source.example/article", SourceStatus.READ),
        ("https://source.example/unavailable", SourceStatus.FAILED),
    ]
    assert sources[0].title == "Article"
    assert sources[0].status_code == 200
    assert sources[1].failure_type == "TimeoutError"
    assert "PRIVATE RESPONSE BODY" not in str(sources)
