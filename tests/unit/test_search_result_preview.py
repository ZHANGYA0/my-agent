from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, SourceReference, SourceReferenceKind, ToolCall
from my_agent.tools.builtin.search import WebSearchTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import WebSearchHit, WebSearchResult
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import result_fits
from my_agent.tools.results import LocalToolResultStore


class _SearchClient:
    def __init__(self, snippet: str) -> None:
        self.snippet = snippet

    async def search(self, query: str, **kwargs: object) -> WebSearchResult:
        del kwargs
        return WebSearchResult(
            query=query,
            results=[
                WebSearchHit(
                    title=f"Independent source {rank}",
                    url=f"https://source-{rank}.example/work",
                    snippet=self.snippet,
                )
                # Eight valid 4K excerpts exceed the shared 10K-token inline budget.
                for rank in range(1, 9)
            ],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("snippet", ["A" * 4000, "证据" * 2000], ids=["ascii", "chinese"])
async def test_long_search_excerpts_do_not_hide_middle_source_identities(
    tmp_path: Path,
    snippet: str,
) -> None:
    store = LocalToolResultStore(tmp_path / "results")
    tool = WebSearchTool(_SearchClient(snippet))
    executor = DefaultToolExecutor(
        ToolRegistry([tool]),
        result_store=store,
    )
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    outcome = await executor.execute_with_artifacts(
        ToolCall(
            call_id="search",
            name="web_search",
            arguments={"query": "unrelated book", "max_results": 8},
        ),
        context,
    )
    envelope = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result("search", "web_search", outcome.output),
            context.run_id,
            tool.spec,
        ).content
        or "{}"
    )
    assert envelope["delivery_status"] == "partial"
    assert "https://source-3.example/work" in outcome.output
    assert envelope["search_result_index"]["omitted_count"] == 0
    assert [item["rank"] for item in envelope["search_result_index"]["items"]] == list(range(1, 9))
    chunk = await store.read_text(
        f"tool-result://{context.run_id}/{outcome.artifacts[0].sha256}",
        run_id=context.run_id,
        offset_bytes=0,
        limit_bytes=envelope["total_bytes"],
    )
    original = decode_tool_result(chunk.content)
    assert original["results"][2]["snippet"] == snippet
    assert "search_result_index" not in original
    assert result_fits("web_search", "search", max_bytes=tool.spec.max_result_bytes)(envelope)
    assert "tail_preview" not in envelope
    assert envelope["next_cursor"] is not None


def test_source_index_is_bounded_and_never_truncates_a_url() -> None:
    from my_agent.tools.executor import _search_result_index

    sources = [
        SourceReference(
            kind=SourceReferenceKind.SEARCH_RESULT,
            rank=1,
            title="长标题" * 100,
            url="https://example.org/" + "x" * 3500,
        ),
        SourceReference(
            kind=SourceReferenceKind.SEARCH_RESULT,
            rank=2,
            title="Small source",
            url="https://small.example/",
        ),
    ]
    index = _search_result_index(sources, budget=600)
    assert index is not None
    assert index["omitted_count"] == 1
    assert index["items"] == [{"rank": 2, "title": "Small source", "url": "https://small.example/"}]
    assert len(json.dumps(index, ensure_ascii=False).encode()) <= 600


def test_page_read_sources_do_not_gain_search_index() -> None:
    from my_agent.tools.executor import _search_result_index

    assert (
        _search_result_index(
            [
                SourceReference(
                    kind=SourceReferenceKind.PAGE_READ,
                    url="https://example.org/",
                )
            ],
            budget=2500,
        )
        is None
    )
