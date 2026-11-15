"""Offline real-executor acceptance for tool-result paging; never calls an LLM."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, RiskLevel, RunState, ToolCall, ToolSpec
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import ResultView, result_fits, serialize_result
from my_agent.tools.results import LocalToolResultStore, StoredToolResult

FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures/tool_result_paging_cases.json"


class CountingStore(LocalToolResultStore):
    saves = 0

    async def save_text(
        self, run_id: Any, call_id: str, content: str, **kwargs: Any
    ) -> StoredToolResult:
        self.saves += 1
        return await super().save_text(run_id, call_id, content, **kwargs)


class FixtureTool:
    def __init__(self, value: Any) -> None:
        self.value = value

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="fixture_result",
            description="Synthetic long result.",
            input_schema={"type": "object", "additionalProperties": False},
            risk_level=RiskLevel.R0_READ_ONLY,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> Any:
        del arguments, context
        return self.value


def make_cases() -> list[tuple[str, Any, str]]:
    specification = decode_tool_result(FIXTURES.read_text(encoding="utf-8"))
    cases: list[tuple[str, Any, str]] = []
    for entry in specification["cases"]:
        kind = entry["kind"]
        if kind == "table":
            rows = [
                f"ROW-{n:04d} | {9999 if n == entry['maximum_row'] else n % 311} | "
                f"Synthetic row evidence {n}"
                for n in range(entry["rows"])
            ]
            value = {
                "source": "synthetic",
                "structure_warning": "Table text may lose "
                "layout; actively verify relevant source images if structure matters.",
                "content": "\n".join(rows),
            }
            needle = f"ROW-{entry['maximum_row']:04d}"
        elif kind == "single_line":
            value = (
                "BEGIN-"
                + '中文🙂"\\\t' * entry["repeats"]
                + "UNIQUE-MIDDLE-NEEDLE"
                + ("long-tail-" * entry["repeats"])
                + "-END"
            )
            needle = "UNIQUE-MIDDLE-NEEDLE"
        elif kind == "unicode":
            value = "\n".join(
                f'{n}: 中文🙂 quote=" slash=\\ tab=\t null=\0' * 3 for n in range(entry["rows"])
            )
            needle = "299:"
        elif kind == "json":
            value = {
                "metadata": {"title": "synthetic JSON"},
                "records": [
                    {"id": n, "text": f"record-{n}: first line\nsecond line 中文🙂"}
                    for n in range(entry["rows"])
                ],
            }
            needle = "record-177:"
        elif kind == "dense":
            value = "\n".join(f"hit-{n:04d} " + "x" * 200 for n in range(entry["rows"]))
            needle = "hit-"
        else:
            value = "a" * entry["prefix_chars"] + "CROSS-BOUNDARY-NEEDLE" + "z" * 4000
            needle = "CROSS-BOUNDARY-NEEDLE"
        cases.append((entry["id"], value, needle))
    return cases


async def exercise_case(root: Path, name: str, value: Any, query: str) -> dict[str, Any]:
    events = InMemoryEventStore()
    store = CountingStore(root / name / "artifacts")
    reader, searcher = ReadToolResultTool(store, events), SearchToolResultTool(store, events)
    executor = DefaultToolExecutor(
        ToolRegistry([FixtureTool(value), reader, searcher]), result_store=store
    )
    context = ToolExecutionContext(run_id=uuid4(), workspace=root)
    await events.append(
        context.run_id,
        EventType.RUN_STARTED,
        {"input": "offline fixture", "model": "none", "instructions": "test"},
    )
    initial_call = ToolCall(call_id="initial", name="fixture_result", arguments={})
    initial = await executor.execute_with_artifacts(initial_call, context)
    assert initial.output == serialize_result(value)
    request = DefaultContextBuilder().build(
        RunState(
            run_id=context.run_id,
            items=[
                ModelInputItem.tool_result(initial_call.call_id, initial_call.name, initial.output)
            ],
        ),
        [FixtureTool(value).spec, reader.spec, searcher.spec],
    )
    first: dict[str, Any] = decode_tool_result(request.items[0].content or "{}")
    assert first["delivery_status"] == "partial" and first["recoverable"]
    assert "tail_preview" not in first
    assert result_fits(initial_call.name, initial_call.call_id)(first)
    await events.append(
        context.run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": initial_call.model_dump(mode="json"),
            "output": initial.output,
            "artifact_ids": [a.artifact_id for a in initial.artifacts],
            "output_format": "complete-v1",
        },
    )
    ref = str(first["result_ref"])
    expected = ResultView.from_text(serialize_result(value))
    pages = [first]
    content = first["content"]
    cursor = first["next_cursor"]
    seen: set[str] = set()
    partial = bool(first["partial_line"])
    while cursor is not None:
        assert cursor not in seen
        seen.add(cursor)
        call = ToolCall(
            call_id=f"page-{len(pages)}",
            name="tool_result_read",
            arguments={"ref": ref, "cursor": cursor, "limit": 100},
        )
        outcome = await executor.execute_with_artifacts(call, context)
        page: dict[str, Any] = decode_tool_result(outcome.output)
        assert result_fits(call.name, call.call_id)(page)
        assert "result_ref" not in page and not outcome.artifacts
        assert page["ref"] == ref and page["content"]
        assert "�" not in page["content"]
        if expected.structure_warning:
            assert page["structure_warning"] == expected.structure_warning
        content += page["content"]
        partial |= page["partial_line"]
        pages.append(page)
        cursor = page["next_cursor"]
        assert len(pages) < 2000, "Pagination did not converge."
    assert content == expected.text, "Loss, duplication, or skipped line fragment."
    assert not pages[-1]["has_more"]
    assert store.saves == 1, "Nested result was captured."

    searches: list[dict[str, Any]] = []
    hits: list[dict[str, Any]] = []
    cursor = None
    seen.clear()
    while True:
        arguments: dict[str, Any] = {
            "ref": ref,
            "query": query,
            "max_matches": 20,
            "context_chars": 2048,
            "max_scan_chars": 32768,
        }
        if cursor:
            assert cursor not in seen
            seen.add(cursor)
            arguments["cursor"] = cursor
        call = ToolCall(
            call_id=f"search-{len(searches)}", name="tool_result_search", arguments=arguments
        )
        outcome = await executor.execute_with_artifacts(call, context)
        page = decode_tool_result(outcome.output)
        assert result_fits(call.name, call.call_id)(page)
        assert "result_ref" not in page and not outcome.artifacts
        searches.append(page)
        hits.extend(page["matches"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert len(searches) < 2000, "Search did not converge."
    expected_matches = list(re.finditer(re.escape(query), expected.text, flags=re.ASCII | re.I))
    expected_offsets = [len(expected.text[: hit.start()].encode()) for hit in expected_matches]
    assert [hit["offset_bytes"] for hit in hits] == expected_offsets
    assert store.saves == 1
    hit = hits[0]
    follow = decode_tool_result(
        await executor.execute(
            ToolCall(
                call_id="read-hit",
                name="tool_result_read",
                arguments={"ref": ref, "cursor": hit["read_cursor"], "limit": 100},
            ),
            context,
        )
    )
    assert follow["content"]
    if name == "long_table":
        values = [
            (label, int(number))
            for label, number in re.findall(
                r"(ROW-\d+) \| (\d+) \|",
                content,
            )
        ]
        assert len(values) == len(value["content"].splitlines())
        assert max(values, key=lambda row: row[1]) == ("ROW-0287", 9999)
    source = store.capture_blob_path(initial.artifacts[0].sha256)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert digest == initial.artifacts[0].sha256
    await asyncio.to_thread(_save_case, root, name, value, pages, searches)
    return {
        "case": name,
        "passed": True,
        "read_pages": len(pages),
        "partial_line_seen": partial,
        "search_pages": len(searches),
        "matches": len(hits),
        "original_saved_times": store.saves,
        "source_sha256": digest,
        "original_bytes": source.stat().st_size,
        "readable_lines": len(expected.starts),
        "exact_readable_recovery": True,
        "all_responses_within_shared_budget": True,
        "nested_results": 0,
    }


def _save_case(
    root: Path,
    name: str,
    value: Any,
    pages: list[dict[str, Any]],
    searches: list[dict[str, Any]],
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}-input.txt").write_text(serialize_result(value), encoding="utf-8")
    (root / f"{name}-trace.json").write_text(
        json.dumps(
            {"pages": pages, "search_pages": searches},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


async def verify(output: Path, captured_result: Path | None = None) -> dict[str, Any]:
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    cases = [await exercise_case(output, *case) for case in make_cases()]
    replay = None
    if captured_result is not None:
        snapshot = await asyncio.to_thread(captured_result.read_bytes)
        captured = json.loads(snapshot)
        html = captured["body"]
        rebuilt = {
            key: value
            for key, value in captured.items()
            if key not in {"readable_text", "readable_truncated", "filter_summary"}
        }
        assert rebuilt["body"] == html
        replay_case = await exercise_case(output, "captured_html_replay", rebuilt, "Domestic")
        cases.append(replay_case)
        replay = {
            "snapshot_sha256": hashlib.sha256(snapshot).hexdigest(),
            "source_was_truncated": captured.get("truncated"),
            "delivery_format": "raw_html",
            "readable_text_generated": False,
            "captured_html_preserved_exactly": True,
            "same_page_domestic_sort_link_preserved": "sort=domesticGrossToDate" in html,
            "scope": "Replay of received HTML only, NOT proof of complete source acquisition "
            "or improved GAIA answer correctness.",
        }
    report: dict[str, Any] = {
        "model_calls": 0,
        "scope": "Real executor/storage/tool chain, not LLM behavior.",
        "fixture_sha256": hashlib.sha256(FIXTURES.read_bytes()).hexdigest(),
        "implementation_sha256": await asyncio.to_thread(_implementation_hashes),
        "cases": cases,
    }
    report["captured_html_replay"] = replay
    (output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "# Tool-result paging acceptance",
        "",
        "Offline synthetic fixtures; no LLM calls, no GAIA rerun.",
        "",
        "| Case | Read pages | Search pages | Matches | Exact recovery | Nested results |",
        "| --- | ---: | ---: | ---: | --- | ---: |",
    ]
    lines += [
        f"| {r['case']} | {r['read_pages']} | {r['search_pages']} | {r['matches']} | Yes | 0 |"
        for r in cases
    ]
    lines += [
        "",
        "Input snapshots and complete page/search responses are beside this report.",
        "Budget checks use the same estimator and final serialization as the executor.",
        "Passing these fixtures does not prove a model will choose all necessary reads.",
    ]
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def _implementation_hashes() -> dict[str, str]:
    project = FIXTURES.parents[2]
    paths = [
        "src/my_agent/tools/result_paging.py",
        "src/my_agent/tools/builtin/results.py",
        "src/my_agent/tools/executor.py",
        "src/my_agent/tools/protocol.py",
        "src/my_agent/context/builder.py",
        "src/my_agent/context/tool_delivery.py",
        "src/my_agent/context/tool_text.py",
        "src/my_agent/context/tool_data_boundary.py",
        "src/my_agent/tools/readable.py",
        "src/my_agent/sandbox/capture.py",
        "scripts/verify_tool_result_paging.py",
        "tests/unit/test_tool_result_paging.py",
    ]
    return {path: hashlib.sha256((project / path).read_bytes()).hexdigest() for path in paths}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--captured-result", type=Path)
    args = parser.parse_args()
    report = asyncio.run(verify(args.output_directory, args.captured_result))
    print(json.dumps(report, ensure_ascii=False))
