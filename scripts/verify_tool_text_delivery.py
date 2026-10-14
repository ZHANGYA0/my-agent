"""Replay saved raw HTML through model delivery; no network, LLM or benchmark rerun."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.tool_data_boundary import unwrap_tool_data, wrap_tool_data
from my_agent.context.tool_text import decode_tool_result, render_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, RunState
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.result_paging import ResultView, result_fits
from my_agent.tools.results import LocalToolResultStore


async def replay(snapshot: Path, output: Path) -> dict[str, Any]:
    source_bytes = await asyncio.to_thread(snapshot.read_bytes)
    raw = source_bytes.decode("utf-8")
    expected = ResultView.from_text(raw)
    events = InMemoryEventStore()
    run_id = uuid4()
    await events.append(run_id, EventType.TOOL_COMPLETED, {
        "call": {"call_id": "fetch", "name": "web_fetch", "arguments": {}},
        "output": raw, "output_format": "complete-v1",
    })
    reader = ReadToolResultTool(LocalToolResultStore(output / "unused-blobs"), events)
    searcher = SearchToolResultTool(LocalToolResultStore(output / "unused-blobs"), events)
    from my_agent.tools.protocol import ToolExecutionContext

    context = ToolExecutionContext(run_id=run_id, workspace=output)
    source = ModelInputItem.tool_result("fetch", "web_fetch", raw,
                                         context_trust="untrusted_external")
    state = RunState(run_id=run_id, items=[source])
    builder = DefaultContextBuilder()
    request = builder.build(state, [reader.spec, searcher.spec])
    visible = request.items[0].content or ""
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    await asyncio.to_thread((output / "initial-model-visible.txt").write_text,
                           visible, encoding="utf-8", newline="")
    first = decode_tool_result(unwrap_tool_data(visible))
    assert first["source_truncated"] is False
    assert OpenAIResponsesProvider._to_openai_item(  # pyright: ignore[reportPrivateUsage]
        request.items[0])["output"] == visible
    assert state.items[0].content == raw
    recovered, cursor = first["content"], first["next_cursor"]
    pages = 1
    seen: set[str] = set()
    while cursor:
        assert cursor not in seen
        seen.add(cursor)
        data = await reader.execute({"ref": first["ref"], "cursor": cursor, "limit": 2000},
                                    context)
        item = ModelInputItem.tool_result(f"read-{pages}", "tool_result_read",
                                         json.dumps(data, ensure_ascii=False),
                                         context_trust="untrusted_external")
        delivered = builder.build(RunState(run_id=run_id, items=[item]), [reader.spec])
        rendered = delivered.items[0].content or ""
        assert decode_tool_result(unwrap_tool_data(rendered)) == data
        assert result_fits("tool_result_read", max_bytes=reader.spec.max_result_bytes)(data)
        recovered += data["content"]
        cursor, pages = data["next_cursor"], pages + 1
    assert recovered == expected.text
    await asyncio.to_thread((output / "recovered-view.txt").write_text,
                           recovered, encoding="utf-8", newline="")
    # Reproduce the exact range that previously stopped at line 216 / 1099 chars.
    table = await reader.execute({"ref": first["ref"], "start_line": 200, "limit": 60},
                                 context)
    assert len(table["content"]) > 1099 and table["end_line"] >= 217
    assert table["partial_end_line"] and table["next_cursor"]
    displayed_table = wrap_tool_data(render_tool_result(table))
    await asyncio.to_thread((output / "table-read-model-visible.txt").write_text,
                           displayed_table, encoding="utf-8", newline="")
    found = await searcher.execute({"ref": first["ref"], "query": "Domestic"}, context)
    assert found["matches"]
    assert decode_tool_result(render_tool_result(found)) == found
    await asyncio.to_thread((output / "search-model-visible.txt").write_text,
                           wrap_tool_data(render_tool_result(found)), encoding="utf-8", newline="")
    assert await asyncio.to_thread(snapshot.read_bytes) == source_bytes
    assert (await events.load(run_id))[0].payload["output"] == raw
    return {
        "source_file": str(await asyncio.to_thread(snapshot.resolve)),
        "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "original_event_unchanged": True, "source_file_unchanged": True,
        "exact_view_recovery": True, "read_pages": pages,
        "old_range_content_characters": 1099,
        "new_range_content_characters": len(table["content"]),
        "new_range_start_line": table["start_line"],
        "new_range_end_line": table["end_line"],
        "new_range_partial_end_line": table["partial_end_line"],
        "model_calls": 0, "network_calls": 0,
        "scope": "Saved-source delivery replay, not a GAIA accuracy retest.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    report = asyncio.run(replay(args.snapshot, args.output_directory))
    (args.output_directory / "report.json").write_text(json.dumps(report, indent=2),
                                                       encoding="utf-8")
    print(json.dumps(report))
