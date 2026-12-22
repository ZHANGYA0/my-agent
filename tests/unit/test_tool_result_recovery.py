from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_result_recovery import (
    attach_notice,
    collect_manifest,
    manifest_from_events,
    manifest_text,
)
from my_agent.domain.context_recovery import ToolResultRecoveryManifest
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import ResultView, read_page
from my_agent.tools.results import LocalToolResultStore


async def start(store: InMemoryEventStore, run: UUID, **extra: object) -> None:
    await store.append(
        run,
        EventType.RUN_STARTED,
        {
            "input": "task",
            "model": "fixture",
            "instructions": "",
            "workspace_root": "root",
            "workspace_key": "key",
        },
        **extra,
    )


async def result(
    store: InMemoryEventStore,
    run: UUID,
    name: str,
    output: str,
    arguments: dict[str, object] | None = None,
    *,
    failed: bool = False,
    complete: bool = True,
) -> tuple[ModelInputItem, AgentEvent]:
    call = ToolCall(call_id=uuid4().hex, name=name, arguments=arguments or {})
    event = await store.append(
        run,
        EventType.TOOL_FAILED if failed else EventType.TOOL_COMPLETED,
        {
            "call": call.model_dump(mode="json"),
            "output": output,
            **({"output_format": "complete-v1"} if complete else {}),
        },
    )
    return ModelInputItem.tool_result(call.call_id, name, output, is_error=failed), event


async def commit(
    store: InMemoryEventStore,
    run: UUID,
    manifest: ToolResultRecoveryManifest,
    *,
    event_type: EventType = EventType.CONTEXT_COMPACTED,
) -> None:
    await store.append(
        run,
        event_type,
        {
            "recovery_manifest": manifest.model_dump(mode="json"),
            "source": {
                "contains_summary": False,
                "sha256": "0" * 64,
                "item_start": 0,
                "item_end_exclusive": 1,
            },
            "trust_level": "structure_validated_untrusted",
            "nesting_depth": 1,
            "replacement": ModelInputItem.message("user", "summary")
            .model_copy(
                update={
                    "context_origin": "compacted_summary",
                    "context_trust": "structure_validated_untrusted",
                    "context_recovery_ref": manifest.ref,
                }
            )
            .model_dump(mode="json"),
        },
    )


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("skill_read", {"name": "deploy"}),
        ("read_text_file", {"path": "deployment-guide.md"}),
        ("database_query", {}),
        ("run_command", {}),
    ],
)
async def test_sources_share_one_path_without_copying_body(
    name: str,
    arguments: dict[str, object],
) -> None:
    store, run = InMemoryEventStore(), uuid4()
    await start(store, run)
    body = "EXACT-INSTRUCTION-DO-NOT-INLINE\n" * 300
    item, event = await result(store, run, name, body, arguments)
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None
    (entry,) = manifest.entries
    assert entry.result_ref == f"tool-event://{run}/{event.payload['call']['call_id']}"
    assert entry.result_sha256 == hashlib.sha256(body.encode()).hexdigest()
    assert entry.tool_name == name
    assert "EXACT-INSTRUCTION" not in manifest_text(manifest)
    if name == "skill_read":
        assert entry.source == {"skill": "deploy"}
    if name == "read_text_file":
        assert entry.source == {"path": "deployment-guide.md"}


async def test_empty_or_unpersisted_results_do_not_invent_refs() -> None:
    store, run = InMemoryEventStore(), uuid4()
    assert await collect_manifest([ModelInputItem.message("user", "task")], run, store.load) is None
    assert (
        await collect_manifest(
            [ModelInputItem.tool_result("unknown", "read", "x")], run, store.load
        )
        is None
    )


async def test_roll_forward_merges_prior_manifest_and_reread_ranges() -> None:
    store, run = InMemoryEventStore(), uuid4()
    await start(store, run)
    item, _ = await result(store, run, "read_text_file", "line1\nline2", {"path": "guide.md"})
    first = await collect_manifest([item], run, store.load)
    assert first is not None
    await commit(store, run, first)
    summary = ModelInputItem.message("user", "Summary omits paths.").model_copy(
        update={"context_recovery_ref": first.ref}
    )
    page, _ = await result(
        store,
        run,
        "tool_result_read",
        json.dumps({"start_line": 1, "end_line": 1, "content": "line1"}),
        {"ref": first.entries[0].result_ref},
    )
    index_page, _ = await result(store, run, "tool_result_read", "index text", {"ref": first.ref})
    second = await collect_manifest([summary, item, page, index_page], run, store.load)
    assert second is not None
    assert len(second.entries) == 1
    assert second.entries[0].read_ranges == [(first.entries[0].result_ref, 1, 1)]
    assert second.entries[0].result_ref == first.entries[0].result_ref
    await commit(store, run, second)
    third = await collect_manifest(
        [summary.model_copy(update={"context_recovery_ref": second.ref})], run, store.load
    )
    assert third is not None and third.entries == second.entries


@pytest.mark.parametrize(
    "failed,output,complete,capture",
    [
        (True, "error diagnostics", True, "complete"),
        (False, '{"capture_error":"artifact_copy_failed"}', True, "complete"),
        (False, '{"capture_error":"incomplete"}', False, "partial"),
        (False, '{"source_truncated":true,"capture_error":"source_failed"}', True, "partial"),
        (False, '{"truncated":true,"recoverable":false}', False, "unavailable"),
    ],
)
async def test_failure_and_capture_status_are_separate(
    failed: bool,
    output: str,
    complete: bool,
    capture: str,
) -> None:
    store, run = InMemoryEventStore(), uuid4()
    item, _ = await result(store, run, "query", output, failed=failed, complete=complete)
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None
    entry = manifest.entries[0]
    assert entry.capture_status == capture
    assert entry.source_status == ("failed" if failed else "completed")
    assert ("read" in entry.reading_entry()) == (capture != "unavailable")


async def test_budget_bounds_preview_but_keeps_full_index() -> None:
    store, run = InMemoryEventStore(), uuid4()
    items = [
        (await result(store, run, "read_text_file", "body", {"path": f"guide-{i}.md"}))[0]
        for i in range(30)
    ]
    manifest = await collect_manifest(items, run, store.load)
    assert manifest is not None
    replacement, diagnostics = attach_notice(
        ModelInputItem.message("user", "SUMMARY"), manifest, HeuristicTokenEstimator(), 800
    )
    assert 0 < diagnostics["preview_count"] < 30
    assert diagnostics["estimated_notice_tokens"] <= 800
    assert len(manifest.entries) == 30
    assert manifest.ref in (replacement.content or "")
    assert "guide-29.md" in (replacement.content or "")
    assert "guide-0.md" not in (replacement.content or "")
    assert "body" not in (replacement.content or "")
    with pytest.raises(ValueError, match="entry point"):
        attach_notice(
            ModelInputItem.message("user", "SUMMARY"), manifest, HeuristicTokenEstimator(), 50
        )


async def test_index_is_readable_searchable_and_original_is_immutable(tmp_path: Path) -> None:
    store, run = InMemoryEventStore(), uuid4()
    await start(store, run)
    raw = "SOP-v1\nCheck approval, then publish."
    item, _ = await result(store, run, "read_text_file", raw, {"path": "sop.md"})
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None
    await commit(store, run, manifest)
    (tmp_path / "sop.md").write_text("SOP-v2", encoding="utf-8")
    blobs = LocalToolResultStore(tmp_path / "blobs")
    registry = ToolRegistry([ReadToolResultTool(blobs, store), SearchToolResultTool(blobs, store)])
    executor = DefaultToolExecutor(registry)
    context = ToolExecutionContext(run_id=run, workspace=tmp_path)
    index = await executor.execute(
        ToolCall(
            call_id="index", name="tool_result_read", arguments={"ref": manifest.ref, "limit": 1}
        ),
        context,
    )
    page = json.loads(index)
    assert page["total_lines"] == 1 and not page["has_more"]
    assert json.loads(page["content"])["source_file"]["path"] == "sop.md"
    # Old manifests keep the heading line and cursor coordinates.
    legacy = ToolResultRecoveryManifest(
        run_id=run, entries=manifest.entries, version="tool-result-recovery-v1"
    )
    await commit(store, run, legacy)
    page = await registry.get("tool_result_read").execute({"ref": legacy.ref, "limit": 1}, context)
    assert page["has_more"] and page["total_lines"] == 2
    next_page = await registry.get("tool_result_read").execute(
        {"ref": legacy.ref, "cursor": page["next_cursor"]}, context
    )
    assert "sop.md" in next_page["content"]
    hit = await registry.get("tool_result_search").execute(
        {"ref": manifest.ref, "query": "sop.md"}, context
    )
    assert hit["matches"]
    original = await registry.get("tool_result_read").execute(
        {"ref": manifest.entries[0].result_ref}, context
    )
    assert original["content"] == raw
    assert "SOP-v2" not in original["content"]


@pytest.mark.parametrize("same_conversation,same_workspace", [(False, True), (True, False)])
async def test_index_uses_existing_conversation_workspace_authorization(
    tmp_path: Path,
    same_conversation: bool,
    same_workspace: bool,
) -> None:
    store, run, current = InMemoryEventStore(), uuid4(), uuid4()
    await start(store, run)
    item, _ = await result(store, run, "read_text_file", "old")
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None
    await commit(store, run, manifest)
    if same_conversation:
        await store.append(
            current,
            EventType.RUN_STARTED,
            {
                "input": "next",
                "model": "fixture",
                "instructions": "",
                "workspace_key": "other" if not same_workspace else "key",
                "workspace_root": "root",
            },
            conversation_id=run,
            parent_run_id=run,
        )
    else:
        await start(store, current)
    reader = ReadToolResultTool(LocalToolResultStore(tmp_path / "blobs"), store)
    with pytest.raises(PermissionError):
        await reader.execute(
            {"ref": manifest.ref}, ToolExecutionContext(run_id=current, workspace=tmp_path)
        )


async def test_same_workspace_followup_can_read_manifest(tmp_path: Path) -> None:
    store, run, current = InMemoryEventStore(), uuid4(), uuid4()
    await start(store, run)
    item, _ = await result(store, run, "query", "original")
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None
    await commit(store, run, manifest)
    await store.append(run, EventType.RUN_COMPLETED, {"output": "done"})
    await store.append(
        current,
        EventType.RUN_STARTED,
        {
            "input": "next",
            "model": "fixture",
            "instructions": "",
            "workspace_key": "key",
            "workspace_root": "root",
        },
        conversation_id=run,
        parent_run_id=run,
    )
    reader = ReadToolResultTool(LocalToolResultStore(tmp_path / "blobs"), store)
    output = await reader.execute(
        {"ref": manifest.ref}, ToolExecutionContext(run_id=current, workspace=tmp_path)
    )
    assert manifest.entries[0].result_ref in output["content"]


async def test_manifest_requires_committed_compaction_and_correct_binding() -> None:
    store, run = InMemoryEventStore(), uuid4()
    item, _ = await result(store, run, "query", "body")
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None
    await commit(store, run, manifest, event_type=EventType.TOOL_COMPLETED)
    with pytest.raises(FileNotFoundError):
        manifest_from_events(manifest.ref, await store.load(run))
    payload = manifest.model_copy(update={"run_id": uuid4()}).model_dump(mode="json")
    await store.append(run, EventType.CONTEXT_COMPACTED, {"recovery_manifest": payload})
    with pytest.raises(ValueError, match="another run"):
        manifest_from_events(manifest.ref, await store.load(run))


async def test_source_metadata_does_not_copy_arbitrary_arguments_or_output() -> None:
    store, run = InMemoryEventStore(), uuid4()
    item, _ = await result(
        store,
        run,
        "query",
        '{"body":"SECRET_BODY", "headers":"SECRET"}',
        {"token": "SECRET", "headers": "SECRET"},
    )
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None
    assert "SECRET" not in manifest_text(manifest)


async def test_saved_stream_reads_merge_into_the_original_command() -> None:
    store, run = InMemoryEventStore(), uuid4()
    ref = f"tool-result://{run}/{'a' * 64}"
    item, _ = await result(store, run, "run_command", json.dumps({"stdout_ref": ref}))
    page, _ = await result(
        store,
        run,
        "tool_result_read",
        json.dumps({"start_line": 10, "end_line": 20, "content": "output"}),
        {"ref": ref},
    )
    manifest = await collect_manifest([item, page], run, store.load)
    assert manifest is not None and len(manifest.entries) == 1
    entry = manifest.entries[0]
    assert entry.tool_name == "run_command" and entry.read_ranges == [(ref, 10, 20)]
    assert entry.stream_refs == {"stdout_ref": ref}


async def test_nested_pages_across_runs_keep_the_business_source_and_range_views() -> None:
    store = InMemoryEventStore()
    original_run, page_run, current = uuid4(), uuid4(), uuid4()
    original, _ = await result(
        store, original_run, "read_text_file", "EXACT SOP", {"path": "SOP.md"}
    )
    first = await collect_manifest([original], original_run, store.load)
    assert first is not None
    await commit(store, original_run, first)
    inner, _ = await result(
        store,
        page_run,
        "tool_result_read",
        json.dumps({"start_line": 10, "end_line": 20, "content": "EXACT"}),
        {"ref": first.entries[0].result_ref},
    )
    inner_ref = f"tool-event://{page_run}/{inner.call_id}"
    outer, _ = await result(
        store,
        current,
        "tool_result_read",
        json.dumps({"start_line": 1, "end_line": 5, "content": "EXACT"}),
        {"ref": inner_ref},
    )
    summary = ModelInputItem.message("user", "SUMMARY").model_copy(
        update={"context_recovery_ref": first.ref}
    )
    manifest = await collect_manifest([summary, outer], current, store.load)
    assert manifest is not None and len(manifest.entries) == 1
    entry = manifest.entries[0]
    assert entry.result_ref == first.entries[0].result_ref
    assert entry.source_run_id == original_run and entry.source == {"path": "SOP.md"}
    assert set(entry.read_ranges) == {(inner_ref, 1, 5), (entry.result_ref, 10, 20)}


async def test_nested_index_pages_inherit_entries_without_index_of_index() -> None:
    store, run = InMemoryEventStore(), uuid4()
    original, _ = await result(store, run, "query", "BUSINESS EVIDENCE")
    first = await collect_manifest([original], run, store.load)
    assert first is not None
    await commit(store, run, first)
    index_page, _ = await result(store, run, "tool_result_read", "index page", {"ref": first.ref})
    outer, _ = await result(
        store,
        run,
        "tool_result_read",
        json.dumps({"start_line": 1, "end_line": 2, "content": "index page"}),
        {"ref": f"tool-event://{run}/{index_page.call_id}"},
    )
    manifest = await collect_manifest([outer], run, store.load)
    assert manifest is not None and manifest.entries == first.entries


async def test_nested_page_of_failed_read_preserves_failure_evidence() -> None:
    store, run = InMemoryEventStore(), uuid4()
    failed, _ = await result(
        store,
        run,
        "tool_result_read",
        "Permission denied",
        {"ref": f"tool-event://{uuid4()}/missing"},
        failed=True,
    )
    outer, _ = await result(
        store,
        run,
        "tool_result_read",
        "Permission denied",
        {"ref": f"tool-event://{run}/{failed.call_id}"},
    )
    manifest = await collect_manifest([outer], run, store.load)
    assert manifest is not None and len(manifest.entries) == 1
    assert manifest.entries[0].source_status == "failed"
    assert manifest.entries[0].call_id == failed.call_id


async def test_cyclic_page_chain_fails_instead_of_looping_or_fabricating_sources() -> None:
    store, run = InMemoryEventStore(), uuid4()
    for call_id, target in [("a", "b"), ("b", "a")]:
        call = ToolCall(
            call_id=call_id,
            name="tool_result_read",
            arguments={"ref": f"tool-event://{run}/{target}"},
        )
        await store.append(
            run,
            EventType.TOOL_COMPLETED,
            {
                "call": call.model_dump(mode="json"),
                "output": "corrupt historical chain",
                "output_format": "complete-v1",
            },
        )
    with pytest.raises(ValueError, match="Cyclic"):
        await collect_manifest(
            [ModelInputItem.tool_result("a", "tool_result_read", "page")], run, store.load
        )


async def test_additional_copy_failure_keeps_complete_event_readable(tmp_path: Path) -> None:
    store, run = InMemoryEventStore(), uuid4()
    await start(store, run)
    output = json.dumps(
        {
            "stdout": "COMPLETE STDOUT",
            "stderr": "",
            "truncated": False,
            "capture_error": "OSError",
            "recoverable": False,
        }
    )
    item, _ = await result(store, run, "run_command", output)
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None and manifest.entries[0].capture_status == "complete"
    reader = ReadToolResultTool(LocalToolResultStore(tmp_path / "blobs"), store)
    saved = await reader.execute(
        {"ref": manifest.entries[0].result_ref, "offset_bytes": 0, "limit_bytes": 4096},
        ToolExecutionContext(run_id=run, workspace=tmp_path),
    )
    assert saved["content"] == output


async def test_url_labels_omit_embedded_credentials_query_and_fragment() -> None:
    store, run = InMemoryEventStore(), uuid4()
    item, _ = await result(
        store,
        run,
        "web_fetch",
        "body",
        {"url": "https://user:SECRET@example.test/guide?api_key=SECRET#SECRET"},
    )
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None
    assert manifest.entries[0].source == {"url": "https://example.test/guide"}
    assert "SECRET" not in manifest_text(manifest)


async def test_cached_index_rechecks_undone_source(tmp_path: Path) -> None:
    store, run, current = InMemoryEventStore(), uuid4(), uuid4()
    await start(store, run)
    item, _ = await result(store, run, "query", "original")
    manifest = await collect_manifest([item], run, store.load)
    assert manifest is not None
    await commit(store, run, manifest)
    await store.append(run, EventType.RUN_COMPLETED, {"output": "done"})
    await store.append(
        current,
        EventType.RUN_STARTED,
        {
            "input": "undo",
            "model": "fixture",
            "instructions": "",
            "operation": "undo",
            "undo_of_run_id": str(run),
            "workspace_key": "key",
            "workspace_root": "root",
        },
        conversation_id=run,
        parent_run_id=run,
    )
    context = ToolExecutionContext(run_id=current, workspace=tmp_path)
    reader = ReadToolResultTool(LocalToolResultStore(tmp_path / "blobs"), store)
    assert (await reader.execute({"ref": manifest.ref}, context))["content"]
    await store.append(current, EventType.CONVERSATION_UNDO_APPLIED, {"target_run_id": str(run)})
    with pytest.raises(PermissionError):
        await reader.execute({"ref": manifest.ref}, context)


async def test_semantic_index_preview_lines_and_search_preserve_originals(tmp_path: Path) -> None:
    store, run = InMemoryEventStore(), uuid4()
    await start(store, run)
    items = [
        (await result(store, run, "read_text_file", f"original {i}", {"path": f"file-{i}.txt"}))[0]
        for i in range(4)
    ]
    manifest = await collect_manifest(items, run, store.load)
    assert manifest is not None
    for i, entry in enumerate(manifest.entries):
        entry.description = f"description {i}\nline break"
        entry.summary = f"semantic detail {i}\u2028extra"
    await commit(store, run, manifest)
    notice, diag = attach_notice(
        ModelInputItem.message("user", "summary"), manifest, HeuristicTokenEstimator(), 2048
    )
    content = notice.content or ""
    lines = manifest_text(manifest).splitlines()
    assert len(lines) == 4 and diag["preview_count"] == 4
    assert "semantic detail" not in content
    header, preview, *rows = content.splitlines()[-6:]
    assert json.loads(header)["recovery_index"]["total_chars"] == len(manifest_text(manifest))
    assert json.loads(preview)["preview_range_in_recovery_index"] == {
        "start_line": 1,
        "end_line": 4,
        "has_more": False,
        "next_start_line": None,
        "returned_chars": len("\n".join(rows)),
    }
    assert [json.loads(r)["result_ref"] for r in rows] == [
        e.result_ref for e in reversed(manifest.entries)
    ]
    blobs = LocalToolResultStore(tmp_path / "blobs")
    reader, search = ReadToolResultTool(blobs, store), SearchToolResultTool(blobs, store)
    ctx = ToolExecutionContext(run_id=run, workspace=tmp_path)
    page = await reader.execute({"ref": manifest.ref, "start_line": 2, "limit": 2}, ctx)
    assert page["total_lines"] == 4 and page["content"].splitlines() == lines[1:3]
    last = await reader.execute({"ref": manifest.ref, "cursor": page["next_cursor"]}, ctx)
    assert last["content"] == lines[-1] and not last["has_more"]
    hit = await search.execute(
        {"ref": manifest.ref, "query": "semantic detail 2", "context_chars": 0}, ctx
    )
    match = hit["matches"][0]
    assert match["line"] == 2 and match["result_ref"] == manifest.entries[2].result_ref
    assert (await reader.execute({"ref": match["result_ref"]}, ctx))["content"] == "original 2"
    assert not (await search.execute({"ref": manifest.ref, "query": "original 2"}, ctx))["matches"]
    # A new access to the source must not wipe the previous semantic fields.
    rolled = await collect_manifest([notice, items[2]], run, store.load)
    assert rolled is not None and len(rolled.entries) == 4
    assert rolled.entries[-1].summary == manifest.entries[2].summary


def test_index_page_prefers_complete_rows_and_continues_an_oversized_row() -> None:
    raw = "first\n" + "x" * 50 + "\nthird"
    view = ResultView.from_text(raw, tool_name="context-recovery")
    ref = f"context-recovery://{uuid4()}/{uuid4()}"

    def fits(page: dict) -> bool:
        return len(page["content"]) <= 12

    page = read_page(view, ref, fits)
    assert page["content"] == "first\n" and not page["partial_end_line"]
    text = page["content"]
    page = read_page(view, ref, fits, cursor=page["next_cursor"])
    assert page["start_line"] == 2 and page["partial_end_line"]
    while True:
        text += page["content"]
        if not page["has_more"]:
            break
        page = read_page(view, ref, fits, cursor=page["next_cursor"])
    assert text == raw
