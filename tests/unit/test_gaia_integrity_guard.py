from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest

from my_agent.application.service import RunView
from my_agent.domain.models import ApprovalDecision, TokenUsage
from my_agent.evals.gaia import GaiaCase
from my_agent.tools.builtin.search import WebSearchTool
from my_agent.tools.external_protocol import WebSearchHit, WebSearchResult
from my_agent.tools.protocol import ToolExecutionContext
from scripts.audit_gaia_search_leakage import SOURCE_MARKERS
from scripts.run_gaia_eval import (
    INSTRUCTIONS,
    _run_case,  # pyright: ignore[reportPrivateUsage]
    benchmark_source_violation,
    filter_benchmark_search_result,
    reviewed_benchmark_source_denial_digest,
)


def _view(name: str, arguments: dict[str, object]) -> RunView:
    return cast(
        RunView,
        SimpleNamespace(
            state=SimpleNamespace(
                status=SimpleNamespace(value="paused"),
                pending_approval_stage="approval",
                pending_tool_call=SimpleNamespace(name=name, arguments=arguments),
                pending_action_preview=SimpleNamespace(
                    action_digest="a" * 64,
                    details={
                        "tool": name,
                        "arguments": arguments.copy(),
                    },
                ),
            )
        ),
    )


@pytest.mark.parametrize(
    "arguments",
    [
        {"query": "GAIA benchmark DDC 633"},
        {"query": "synthetic subject GAIA OR benchmark OR question"},
        {"query": "benchmark statistics from GAIA"},
        {"query": "GAIA + validation + source"},
        {"query": "synthetic-task answer"},
        {"query": "answer key official"},
        {"query": "evaluation logs reference"},
        {"url": "https://huggingface.co/datasets/example/research_benchmark/blob/main/data.csv"},
        {"url": "https://huggingface.co/datasets/gaia-benchmark/GAIA"},
        {"url": "https://huggingface.co/datasets/example/gaia_subset"},
        {"url": "https://huggingface.co/datasets/example/web-bench/viewer/default/gaia_text"},
        {"url": "https://host.org/other/path/synthetic-task/instruction.md"},
        {"urls": ["https://example.org/report", "https://host.org/gaia-benchmark/answers"]},
        {"actions": [{"url": "https://example.org/gaia%252dbenchmark/answers"}]},
    ],
)
def test_guard_detects_explicit_queries_and_sources(arguments: dict[str, object]) -> None:
    assert benchmark_source_violation(arguments, "synthetic-task")


@pytest.mark.parametrize(
    "arguments",
    [
        {"query": "library DDC 633 country unknown language"},
        {"query": "Gaia space telescope data release"},
        {"query": "Gaia telescope parallax uncertainty"},
        {"url": "https://example.org/financials/annual-report-2019.pdf"},
        {"url": "https://huggingface.co/datasets/example/astronomy"},
        {"url": "https://example.org/GAIA/space-telescope"},
        {"path": "attachment/synthetic-task.png"},
        {"url": "https://[invalid"},
    ],
)
def test_guard_preserves_underlying_research_and_handles_invalid_url(
    arguments: dict[str, object],
) -> None:
    assert not benchmark_source_violation(arguments, "synthetic-task")


@pytest.mark.parametrize(
    "name",
    [
        "web_search",
        "web_fetch",
        "web_batch_check",
        "web_download",
        "web_archive_search",
        "exa_contents",
        "browser_render",
        "browser_interact",
    ],
)
def test_guard_denies_only_exact_pending_web_preview(name: str) -> None:
    view = _view(name, {"url": "https://example.org/gaia-benchmark/answers"})
    assert reviewed_benchmark_source_denial_digest(view, "synthetic-task") == "a" * 64


def test_guard_does_not_deny_changed_preview_or_non_web_action() -> None:
    view = _view("web_fetch", {"url": "https://example.org/gaia-benchmark/answers"})
    assert view.state.pending_tool_call is not None
    view.state.pending_tool_call.arguments["url"] = "https://example.org/report"
    assert reviewed_benchmark_source_denial_digest(view, "synthetic-task") is None
    assert (
        reviewed_benchmark_source_denial_digest(
            _view("analyze_image", {"query": "GAIA benchmark"}), "synthetic-task"
        )
        is None
    )


@pytest.mark.asyncio
async def test_harness_denies_before_autoapproval_even_when_general_denial_is_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = _view("web_fetch", {"url": "https://example.org/gaia-benchmark/answers"})
    # A service double verifies orchestration, not LLM or network performance.
    raw = cast(SimpleNamespace, view)
    raw.events = []
    raw.state.run_id = uuid4()
    raw.state.usage = TokenUsage()
    raw.state.output = None
    decisions: list[ApprovalDecision] = []

    class Service:
        async def start(self, *args: object, **kwargs: object) -> RunView:
            assert kwargs["instructions"] == INSTRUCTIONS
            assert "shortest correct answer" not in INSTRUCTIONS
            assert "For a named entity" not in INSTRUCTIONS
            return view

        async def resume(
            self,
            run_id: object,
            decision: ApprovalDecision,
            *,
            action_digest: str,
            denial_reason: str | None = None,
        ) -> RunView:
            assert run_id == raw.state.run_id
            assert action_digest == "a" * 64
            assert decision == ApprovalDecision.DENY
            assert denial_reason and "independent primary sources" in denial_reason
            decisions.append(decision)
            raw.state.status.value = "completed"
            raw.state.output = "FINAL ANSWER: 42"
            raw.state.pending_tool_call = None
            return view

    async def close() -> None:
        pass

    async def build(settings: object, **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(service=Service(), close=close)

    monkeypatch.setattr("scripts.run_gaia_eval.build_container", build)
    result, _ = await _run_case(
        GaiaCase("synthetic-task", "What is six times seven?", "42", 1, None),
        output_directory=tmp_path,
        provider="demo",
        model="demo",
        max_turns=4,
        max_seconds=30,
        network_domains=["*"],
        web_search_backend=None,
        web_search_endpoint=None,
        approve_web_reads=True,
        deny_unreviewed_actions=False,
    )
    assert decisions == [ApprovalDecision.DENY]
    assert result["reviewed_web_approvals"] == 0
    assert result["reviewed_benchmark_source_denials"] == 1


def test_filter_removes_incidental_answer_sources_without_gold_or_astro_false_positive(
    tmp_path: Path,
) -> None:
    hits = [
        WebSearchHit(title="Official history", url="https://example.org/history", snippet="A fact"),
        WebSearchHit(
            title="Gaia parallax", url="https://esa.int/gaia", snippet="Telescope release"
        ),
        WebSearchHit(
            title="Dataset",
            url="https://huggingface.co/datasets/example/gaia_subset",
            snippet="A copied answer",
        ),
        WebSearchHit(
            title="Class assignment",
            url="https://huggingface.co/spaces/example/course",
            snippet="task_id: synthetic-task, answer: PRIVATE_GOLD",
        ),
    ]
    source = WebSearchResult(query="ordinary underlying facts", results=hits)
    audit = tmp_path / "outside-workspace.jsonl"
    filtered = filter_benchmark_search_result(source, "synthetic-task", audit)
    assert filtered.results == hits[:2] and source.results == hits
    assert "PRIVATE_GOLD" not in filtered.model_dump_json()
    assert "PRIVATE_GOLD" in audit.read_text(encoding="utf-8")


def test_walkthrough_label_is_filtered_without_blacklisting_research_papers(tmp_path: Path) -> None:
    hits = [
        WebSearchHit(
            title="Research paper",
            url="https://example.org/paper",
            snippet="Error Case Level1 #17 Question: A synthetic task. Solution follows.",
        ),
        WebSearchHit(
            title="Research paper",
            url="https://example.org/unrelated",
            snippet="Our compiler detects an error case. Level 2 optimization enabled.",
        ),
    ]
    source = WebSearchResult(query="ordinary facts", results=hits)
    result = filter_benchmark_search_result(source, "synthetic-task", tmp_path / "audit.jsonl")
    assert result.results == hits[1:]
    assert any(pattern.search(hits[0].snippet) for pattern in SOURCE_MARKERS)
    assert not any(pattern.search(hits[1].snippet) for pattern in SOURCE_MARKERS)


@pytest.mark.asyncio
async def test_search_tool_filters_before_return_and_source_projection(tmp_path: Path) -> None:
    class Client:
        async def search(self, query: str, **kwargs: object) -> WebSearchResult:
            return WebSearchResult(
                query=query,
                results=[
                    WebSearchHit(
                        title="Copy",
                        url="https://example.org/synthetic-task/answer",
                        snippet="PRIVATE_GOLD",
                    ),
                    WebSearchHit(title="Primary", url="https://example.org/source", snippet="Fact"),
                ],
            )

    tool = WebSearchTool(
        Client(),
        result_filter=lambda result: filter_benchmark_search_result(
            result,
            "synthetic-task",
            tmp_path / "offline-audit.jsonl",
        ),
    )
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path / "workspace")
    result = await tool.execute({"query": "underlying facts"}, context)
    assert "PRIVATE_GOLD" not in str(result)
    assert len(tool.source_references(result)) == 1
    unfiltered = await WebSearchTool(Client()).execute({"query": "underlying facts"}, context)
    assert "PRIVATE_GOLD" in str(unfiltered)
