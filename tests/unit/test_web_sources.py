from __future__ import annotations

import json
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
from my_agent.tools.adapters.arquivo_search import ArquivoSearchClient, _normalize_date
from my_agent.tools.adapters.ddgs_bing_search import DdgsBingSearchClient
from my_agent.tools.adapters.exa_search import ExaSearchClient
from my_agent.tools.adapters.searxng_search import SearxngSearchClient
from my_agent.tools.builtin.archive import WebArchiveSearchTool
from my_agent.tools.builtin.download import WebDownloadTool
from my_agent.tools.builtin.search import WebSearchTool
from my_agent.tools.builtin.web_batch import WebBatchCheckTool
from my_agent.tools.executor import DefaultToolExecutor, ToolArgumentsError
from my_agent.tools.external_protocol import (
    WebDownloadResult,
    WebFetchResult,
    WebSearchHit,
    WebSearchResult,
)
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class _AllowPolicy:
    async def evaluate(
        self, spec: ToolSpec, call: ToolCall, context: ToolExecutionContext
    ) -> PolicyDecision:
        del spec, call, context
        return PolicyDecision(outcome=PolicyOutcome.ALLOW, reason="controlled test")


@pytest.mark.parametrize(
    ("value", "start", "end"),
    [
        ("2024-02", "20240201000000", "20240229235959"),
        ("2023-02", "20230201000000", "20230228235959"),
        ("2022-12", "20221201000000", "20221231235959"),
        ("2020", "20200101000000", "20201231235959"),
        ("2020-03-14", "20200314000000", "20200314235959"),
    ],
)
def test_archive_date_precision_expands_inclusive_bounds(
    value: str,
    start: str,
    end: str,
) -> None:
    assert _normalize_date(value, end=False) == start
    assert _normalize_date(value, end=True) == end


@pytest.mark.parametrize("value", ["2024-13", "2023-02-29", "0000", "0000-01"])
def test_archive_rejects_invalid_calendar_dates(value: str) -> None:
    with pytest.raises(ValueError):
        _normalize_date(value, end=False)


async def test_arquivo_adapter_returns_timestamped_bounded_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_validate(
        url: str, *, allow_private_networks: bool, allowed_domains: tuple[str, ...]
    ) -> None:
        assert url == "https://arquivo.pt/textsearch"
        assert allow_private_networks is False
        assert allowed_domains == ("arquivo.pt",)

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.params["q"] == "historical evidence"
        assert request.url.params["siteSearch"] == "source.example"
        assert request.url.params["from"] == "20200101000000"
        assert request.url.params["to"] == "20201231235959"
        assert request.url.params["maxItems"] == "2"
        return httpx.Response(
            200,
            json={
                "response_items": [
                    {
                        "title": "<b>Archived</b> page",
                        "originalURL": "https://source.example/page",
                        "linkToNoFrame": "https://arquivo.pt/noFrame/replay/20200601000000id_/https://source.example/page",
                        "linkToExtractedText": "https://arquivo.pt/textextracted?id=one",
                        "tstamp": "20200601000000",
                        "snippet": "Past &amp; verified",
                    },
                    {
                        "title": "Unsafe",
                        "originalURL": "file:///private",
                        "linkToNoFrame": "https://arquivo.pt/noFrame/replay/2020/file",
                        "tstamp": "20200101000000",
                    },
                ]
            },
        )

    monkeypatch.setattr(
        "my_agent.tools.adapters.arquivo_search.validate_network_target", fake_validate
    )
    client = ArquivoSearchClient(
        allowed_domains=("arquivo.pt",), transport=httpx.MockTransport(handler)
    )
    result = await client.search(
        "historical evidence",
        site="https://source.example",
        from_date="2020",
        to_date="2020",
        max_results=2,
        timeout_seconds=5,
    )

    assert len(result.results) == 1
    assert result.results[0].title == "Archived page"
    assert result.results[0].captured_at == "20200601000000"
    assert result.results[0].snippet == "Past & verified"


@pytest.mark.parametrize(
    "original_url",
    [
        "http://source.example/gallery",
        "https://source.example/gallery",
    ],
)
async def test_archive_url_history_keeps_pagination_after_date_filtering(
    monkeypatch: pytest.MonkeyPatch,
    original_url: str,
) -> None:
    async def allow_target(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.scheme == "https" and request.url.host == "arquivo.pt"
        assert request.url.params["versionHistory"] == original_url
        assert "q" not in request.url.params
        assert request.url.params["from"] == "20240201000000"
        assert request.url.params["to"] == "20240229235959"
        assert request.url.params["offset"] == "0"
        return httpx.Response(
            200,
            json={
                "estimated_nr_results": "3",
                "next_page": "https://arquivo.pt/textsearch?versionHistory=x&offset=2",
                "response_items": [
                    {
                        "originalURL": "https://source.example/gallery",
                        "linkToArchive": "https://arquivo.pt/wayback/20250101000000/https://source.example/gallery",
                        "tstamp": "20250101000000",
                    },
                    {
                        "originalURL": "https://source.example/gallery",
                        "linkToArchive": "https://arquivo.pt/wayback/20240229010000/https://source.example/gallery",
                        "tstamp": "20240229010000",
                    },
                ],
            },
        )

    monkeypatch.setattr(
        "my_agent.tools.adapters.arquivo_search.validate_network_target",
        allow_target,
    )
    result = await ArquivoSearchClient(transport=httpx.MockTransport(handler)).search(
        "",
        url=original_url,
        site=None,
        from_date="2024-02",
        to_date="2024-02",
        max_results=2,
        timeout_seconds=5,
    )

    assert len(result.results) == 1
    assert result.results[0].captured_at == "20240229010000"
    assert result.results[0].archive_url.startswith("https://arquivo.pt/wayback/")
    assert result.next_offset == 2
    assert result.estimated_total == 3


async def test_archive_search_tool_exposes_timestamped_capture_source(
    tmp_path: Path,
) -> None:
    class ArchiveClient:
        async def search(
            self,
            query: str,
            *,
            site: str | None,
            from_date: str | None,
            to_date: str | None,
            max_results: int,
            timeout_seconds: float,
            url: str | None = None,
            offset: int = 0,
        ) -> Any:
            del site, from_date, to_date, max_results, timeout_seconds, url, offset
            from my_agent.tools.external_protocol import WebArchiveHit, WebArchiveSearchResult

            return WebArchiveSearchResult(
                query=query,
                results=[
                    WebArchiveHit(
                        title="Historical source",
                        original_url="https://source.example/page",
                        archive_url="https://arquivo.pt/noFrame/replay/20200601000000id_/https://source.example/page",
                        text_url=None,
                        captured_at="20200601000000",
                        snippet="Evidence",
                    )
                ],
            )

    tool = WebArchiveSearchTool(ArchiveClient())  # type: ignore[arg-type]
    registry = ToolRegistry([tool])
    outcome = await DefaultToolExecutor(registry).execute_with_artifacts(
        ToolCall(
            call_id="archive-1",
            name="web_archive_search",
            arguments={
                "query": "historical evidence",
                "site": "source.example",
                "from_date": "2020-02",
                "to_date": "2020-12",
            },
        ),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    payload = json.loads(outcome.output)
    assert payload["results"][0]["captured_at"] == "20200601000000"
    assert outcome.sources[0].url.startswith("https://arquivo.pt/noFrame/replay/")
    assert outcome.sources[0].rank == 1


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


async def test_exa_adapter_posts_authenticated_query_and_sanitizes_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_validate(
        url: str, *, allow_private_networks: bool, allowed_domains: tuple[str, ...]
    ) -> None:
        assert url == "https://api.exa.ai/search"
        assert allow_private_networks is False
        assert allowed_domains == ("api.exa.ai",)

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.exa.ai/search"
        assert request.headers["x-api-key"] == "test-secret"
        assert request.headers["content-type"] == "application/json"
        assert json.loads(request.content) == {
            "query": "agent source",
            "type": "auto",
            "numResults": 2,
            "contents": {"highlights": True},
        }
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "<b>Primary</b>",
                        "url": "https://source.example/one",
                        "highlights": ["A &amp; B", "<i>Current</i> evidence"],
                    },
                    {"title": "Unsafe", "url": "file:///private.txt", "summary": "ignored"},
                    {"title": "Second", "url": "https://source.example/two", "summary": "Older"},
                ]
            },
        )

    monkeypatch.setattr("my_agent.tools.adapters.exa_search.validate_network_target", fake_validate)
    client = ExaSearchClient(
        "test-secret", allowed_domains=("api.exa.ai",), transport=httpx.MockTransport(handler)
    )
    result = await client.search("agent source", max_results=2, language="en", timeout_seconds=5)
    assert [hit.url for hit in result.results] == [
        "https://source.example/one",
        "https://source.example/two",
    ]
    assert result.results[0].title == "Primary"
    assert result.results[0].snippet == "A & B Current evidence"
    assert result.results[1].snippet == "Older"


async def test_exa_adapter_rejects_error_and_never_displays_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_validate(
        url: str, *, allow_private_networks: bool, allowed_domains: tuple[str, ...]
    ) -> None:
        del url, allow_private_networks, allowed_domains

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(401, json={"error": "test-secret is invalid"})

    monkeypatch.setattr("my_agent.tools.adapters.exa_search.validate_network_target", fake_validate)
    client = ExaSearchClient(
        "test-secret", allowed_domains=("api.exa.ai",), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(RuntimeError, match="HTTP 401") as error:
        await client.search("test", max_results=1, language=None, timeout_seconds=5)
    assert "test-secret" not in str(error.value)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"not-json", "invalid_response"),
        (b"{}", "invalid_response"),
        (b"x" * 1_000_001, "size limit"),
    ],
    ids=("invalid-json", "missing-results", "oversized"),
)
async def test_exa_adapter_rejects_invalid_or_oversized_responses(
    monkeypatch: pytest.MonkeyPatch, body: bytes, expected: str
) -> None:
    async def fake_validate(
        url: str, *, allow_private_networks: bool, allowed_domains: tuple[str, ...]
    ) -> None:
        del url, allow_private_networks, allowed_domains

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, content=body)

    monkeypatch.setattr("my_agent.tools.adapters.exa_search.validate_network_target", fake_validate)
    client = ExaSearchClient("test-secret", transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match=expected):
        await client.search("test", max_results=1, language=None, timeout_seconds=5)


async def test_exa_adapter_requires_approved_search_domain() -> None:
    client = ExaSearchClient("test-secret", allowed_domains=())
    with pytest.raises(PermissionError, match="not allowlisted"):
        await client.search("test", max_results=1, language=None, timeout_seconds=5)


async def test_ddgs_bing_adapter_returns_bounded_sanitized_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[object] = []

    async def fake_validate(
        url: str, *, allow_private_networks: bool, allowed_domains: tuple[str, ...]
    ) -> None:
        captured.extend([url, allow_private_networks, allowed_domains])

    def fake_search(query: str, limit: int, region: str, timeout: float) -> list[object]:
        captured.extend([query, limit, region, timeout])
        return [
            {"title": "<b>Primary</b>", "href": "https://source.example/one", "body": "A &amp; B"},
            {"title": "Unsafe", "href": "file:///private.txt", "body": "ignored"},
            {"title": "Second", "href": "https://source.example/two", "body": "Result"},
        ]

    monkeypatch.setattr("my_agent.tools.adapters.ddgs_bing_search._search_sync", fake_search)
    monkeypatch.setattr(
        "my_agent.tools.adapters.ddgs_bing_search.validate_network_target", fake_validate
    )
    client = DdgsBingSearchClient(allowed_domains=("www.bing.com",))
    result = await client.search("agent source", max_results=2, language="en-US", timeout_seconds=5)

    assert captured == [
        "https://www.bing.com/search",
        False,
        ("www.bing.com",),
        "agent source",
        2,
        "us-en",
        5,
    ]
    assert [item.url for item in result.results] == [
        "https://source.example/one",
        "https://source.example/two",
    ]
    assert result.results[0].title == "Primary"
    assert result.results[0].snippet == "A & B"


async def test_ddgs_bing_requires_approved_search_domain() -> None:
    client = DdgsBingSearchClient(allowed_domains=())
    with pytest.raises(PermissionError, match="not allowlisted"):
        await client.search("test", max_results=1, language=None, timeout_seconds=5)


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
                last_modified="Wed, 08 Oct 2025 10:00:00 GMT",
                etag='"report-v1"',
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
    payload = json.loads(outcome.output)
    assert payload["path"] == "sources/report.pdf"
    assert payload["last_modified"] == "Wed, 08 Oct 2025 10:00:00 GMT"
    assert payload["etag"] == '"report-v1"'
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


async def test_large_download_has_explicit_budget_and_never_enters_model_context(
    tmp_path: Path,
) -> None:
    content = b"bounded binary fixture\n" * 1_400_000
    budgets: list[int] = []

    class Downloader:
        async def download(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
        ) -> WebDownloadResult:
            del timeout_seconds
            budgets.append(max_bytes)
            return WebDownloadResult(
                url=url,
                status_code=200,
                content_type="application/octet-stream",
                content=content[:max_bytes],
                truncated=len(content) > max_bytes,
            )

    executor = DefaultToolExecutor(ToolRegistry([WebDownloadTool(Downloader())]))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    outcome = await executor.execute_with_artifacts(
        ToolCall(
            call_id="large-file",
            name="web_download",
            arguments={
                "url": "https://source.example/archive.bin",
                "path": "archive.bin",
                "max_bytes": 50_000_000,
            },
        ),
        context,
    )
    assert budgets == [50_000_000]
    assert (tmp_path / "archive.bin").read_bytes() == content
    assert json.loads(outcome.output)["total_bytes"] == len(content)
    assert len(content) > 25_000_000
    assert len(outcome.output.encode()) < 2000
    with pytest.raises(ToolArgumentsError):
        executor.validate(
            ToolCall(
                call_id="too-large",
                name="web_download",
                arguments={
                    "url": "https://source.example/archive.bin",
                    "path": "oversized.bin",
                    "max_bytes": 50_000_001,
                },
            )
        )
    assert len(budgets) == 1


async def test_web_batch_check_returns_only_bounded_literal_evidence(tmp_path: Path) -> None:
    class Client:
        async def fetch(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            del timeout_seconds, max_bytes, headers
            body = "Author supplied PostScript download" if url.endswith("one") else "PDF only"
            return WebFetchResult(
                url=url,
                status_code=200,
                content_type="text/html",
                body=body,
            )

    tool = WebBatchCheckTool(Client())
    result = await tool.execute(
        {
            "urls": ["https://example.test/one", "https://example.test/two"],
            "needles": ["PostScript"],
        },
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert result["checked"] == 2
    assert result["summary"] == {
        "successful": 2,
        "failed": 0,
        "matched_any": 1,
        "unmatched": 1,
        "matches_by_needle": {"PostScript": 1},
        "status_codes": {"200": 2},
        "failures_by_error": {},
    }
    assert result["results"][0]["matches"] == ["PostScript"]
    assert result["results"][1]["matches"] == []
    assert "Author supplied" in result["results"][0]["snippets"]["PostScript"]
    with pytest.raises(ValueError, match="unique"):
        await tool.execute(
            {
                "urls": ["https://example.test/one", "https://example.test/one"],
                "needles": ["PostScript"],
            },
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    with pytest.raises(ValueError, match="needles must be unique"):
        await tool.execute(
            {
                "urls": ["https://example.test/one"],
                "needles": ["PostScript", "postscript"],
            },
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )


async def test_web_batch_check_summary_counts_failures_separately(tmp_path: Path) -> None:
    class Client:
        async def fetch(
            self,
            url: str,
            *,
            timeout_seconds: float,
            max_bytes: int,
            headers: dict[str, str] | None = None,
        ) -> WebFetchResult:
            del timeout_seconds, max_bytes, headers
            if url.endswith("failed"):
                raise TimeoutError("unavailable")
            return WebFetchResult(
                url=url,
                status_code=206,
                content_type="text/plain",
                body="alpha and beta" if url.endswith("both") else "alpha",
            )

    result = await WebBatchCheckTool(Client()).execute(
        {
            "urls": [
                "https://example.test/both",
                "https://example.test/alpha",
                "https://example.test/failed",
            ],
            "needles": ["alpha", "beta", "missing"],
        },
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert result["summary"] == {
        "successful": 2,
        "failed": 1,
        "matched_any": 2,
        "unmatched": 0,
        "matches_by_needle": {"alpha": 2, "beta": 1, "missing": 0},
        "status_codes": {"206": 2},
        "failures_by_error": {"TimeoutError": 1},
    }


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
