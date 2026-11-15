from __future__ import annotations

import json
import re
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ModelRequest, ModelResponse, RunStatus, ToolCall
from my_agent.runtime.invariants import validate_conversation_events
from my_agent.runtime.reducer import reduce_run


class _Compactor:
    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        # Deliberately forget every source: preservation cannot depend on the summarizer.
        return ContextCompactionResult(
            replacement=ModelInputItem.message("user", "Continue the user's task."),
            summary={"goal": "Continue"},
            prompt_version="fixture",
            compactor="fixture",
        )


class _Provider:
    name = "recovery-fixture"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        user_index = max(i for i, item in enumerate(request.items) if item.role == "user")
        user = request.items[user_index].content
        results = [i for i in request.items[user_index + 1 :] if i.kind == "tool_result"]
        if user == "load" and not results:
            calls = [
                ("skill_read", {"name": "deploy"}),
                ("read_text_file", {"path": "guide.md"}),
                ("echo", {"text": "QUERY-EVIDENCE-V1\n" * 600}),
            ]
        elif user == "resume" and not results:
            # Discover only from model-visible text, never local metadata or test-held refs.
            visible = "\n".join(i.content or "" for i in request.items if i.kind == "message")
            refs = re.findall(r"context-recovery://[0-9a-f-]{36}/[0-9a-f-]{36}", visible)
            assert refs, "Fresh provider cannot discover a source index from its context"
            assert "SOP-EXACT-V1" not in visible
            calls = [
                (
                    "tool_result_search",
                    {
                        "ref": refs[-1],
                        "query": "skill_read",
                        "context_chars": 2048,
                        "max_matches": 1,
                    },
                )
            ]
        elif user == "resume" and len(results) == 1:
            entries = []
            for line in (results[0].content or "").splitlines():
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get("tool_name") == "skill_read":
                    entries.append(entry)
            assert entries, "Saved search output did not expose the original source"
            calls = [("tool_result_read", {"ref": entries[0]["result_ref"], "limit": 20})]
        else:
            if user == "resume":
                assert "SOP-EXACT-V1" in (results[-1].content or ""), results[-1].content
                assert "SOP-EXACT-V2" not in (results[-1].content or "")
            return ModelResponse(final_text="done")
        return ModelResponse(
            tool_calls=[
                ToolCall(call_id=uuid4().hex, name=name, arguments=args) for name, args in calls
            ]
        )


async def test_manual_compaction_rolls_sources_forward_across_restart_without_auto_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("my_agent.composition.bootstrap.system_home", lambda: tmp_path / "user")
    provider = _Provider()
    monkeypatch.setattr("my_agent.composition.bootstrap.build_provider", lambda *_, **__: provider)
    skill = tmp_path / ".agents" / "skills" / "deploy" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: deploy\ndescription: Deployment SOP.\n---\n"
        + "SOP-EXACT-V1\n"
        + "Follow each required step.\n" * 500,
        encoding="utf-8",
    )
    guide = tmp_path / "guide.md"
    guide.write_text("FILE-EXACT-V1\n" * 1000, encoding="utf-8")
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        compaction_enabled=False,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
    )
    container = await build_container(settings)
    try:
        container.runtime._context_compactor = _Compactor()
        first = await container.service.start("load", model="demo", instructions="")
        assert first.state.status == RunStatus.COMPLETED
        conversation = first.state.conversation_id
        assert conversation is not None
        events = [e async for e in container.service.stream_compact(conversation)]
        compacted = next(e for e in events if e.type == EventType.CONVERSATION_CONTEXT_COMPACTED)
        manifest = compacted.payload["recovery_manifest"]
        assert len(manifest["entries"]) == 3
        assert {e["tool_name"] for e in manifest["entries"]} == {
            "skill_read",
            "read_text_file",
            "echo",
        }
        assert "SOP-EXACT-V1" not in json.dumps(manifest)
        assert "SOP-EXACT-V1" not in compacted.payload["replacement"]["content"]
        assert "FILE-EXACT-V1" not in compacted.payload["replacement"]["content"]
        assert not any(e.type == EventType.TOOL_PROPOSED for e in events)
        idle = await container.service.follow_up(
            conversation, "idle", model="demo", instructions=""
        )
        assert idle.state.status == RunStatus.COMPLETED
        assert not any(e.type == EventType.TOOL_PROPOSED for e in idle.events)
        assert "SOP-EXACT-V1" not in provider.requests[-1].model_dump_json()
        assert "tool_result_read" in provider.requests[-1].model_dump_json()
    finally:
        await container.close()

    skill.write_text(
        "---\nname: deploy\ndescription: New SOP.\n---\nSOP-EXACT-V2", encoding="utf-8"
    )
    guide.write_text("FILE-EXACT-V2", encoding="utf-8")
    restarted_provider = _Provider()
    monkeypatch.setattr(
        "my_agent.composition.bootstrap.build_provider", lambda *_, **__: restarted_provider
    )
    reopened = await build_container(settings)
    try:
        reopened.runtime._context_compactor = _Compactor()
        resumed = await reopened.service.follow_up(
            conversation, "resume", model="demo", instructions=""
        )
        assert resumed.state.status == RunStatus.COMPLETED, [
            (e.type, e.payload)
            for e in resumed.events
            if e.type in {EventType.RUN_FAILED, EventType.TOOL_FAILED}
        ]
        completed = [e for e in resumed.events if e.type == EventType.TOOL_COMPLETED]
        assert restarted_provider.requests
        assert [e.payload["call"]["name"] for e in completed] == [
            "tool_result_search",
            "tool_result_read",
        ]
        rolled = [e async for e in reopened.service.stream_compact(conversation)]
        summary = next(e for e in rolled if e.type == EventType.CONVERSATION_CONTEXT_COMPACTED)
        assert summary.payload["source"]["contains_summary"] is True
        assert len(summary.payload["recovery_manifest"]["entries"]) == 3
        assert {e["result_ref"] for e in summary.payload["recovery_manifest"]["entries"]} == {
            e["result_ref"] for e in manifest["entries"]
        }
        all_events = await reopened.event_store.load_conversation(conversation)
        assert validate_conversation_events(all_events) == all_events
    finally:
        await reopened.close()


class _LongProvider:
    """Produce enough real model/tool cycles for repeated Run-local summaries."""

    name = "long-recovery-fixture"

    def __init__(self) -> None:
        self.turn = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.turn += 1
        if self.turn == 1:
            calls = [("skill_read", {"name": "deploy"}), ("read_text_file", {"path": "guide.md"})]
        elif self.turn <= 9:
            calls = [("echo", {"text": f"CYCLE-{self.turn}\n" * 600})]
        else:
            return ModelResponse(final_text="done")
        return ModelResponse(
            tool_calls=[
                ToolCall(call_id=uuid4().hex, name=name, arguments=args) for name, args in calls
            ]
        )


async def test_repeated_run_compaction_restart_and_fresh_provider_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("my_agent.composition.bootstrap.system_home", lambda: tmp_path / "user")
    monkeypatch.setattr(
        "my_agent.composition.bootstrap.build_provider", lambda *_, **__: _LongProvider()
    )
    skill = tmp_path / ".agents" / "skills" / "deploy" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: deploy\ndescription: Deployment SOP.\n---\n"
        + "SOP-EXACT-V1\n"
        + "Required step.\n" * 600,
        encoding="utf-8",
    )
    guide = tmp_path / "guide.md"
    guide.write_text("FILE-EXACT-V1\n" * 800, encoding="utf-8")
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        compaction_enabled=False,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
    )
    container = await build_container(settings)
    summaries = []
    try:
        container.runtime._context_compactor = _Compactor()
        completed_count = 0
        async for event in container.runtime.start("load", model="demo", instructions=""):
            run_id = event.run_id
            if event.type != EventType.TOOL_COMPLETED:
                continue
            completed_count += 1
            if completed_count in {5, 9}:
                state = reduce_run(await container.event_store.load(run_id))
                summary = await container.runtime._v2_compact_current(run_id, state)
                assert summary is not None
                summaries.append(summary)
        assert len(summaries) == 2
        first_refs = {e["result_ref"] for e in summaries[0].payload["recovery_manifest"]["entries"]}
        last_refs = {e["result_ref"] for e in summaries[1].payload["recovery_manifest"]["entries"]}
        assert first_refs <= last_refs
        state = reduce_run(await container.event_store.load(run_id))
        assert state.status == RunStatus.COMPLETED
        assert "SOP-EXACT-V1" not in "\n".join(i.content or "" for i in state.items)
    finally:
        await container.close()

    skill.write_text(
        "---\nname: deploy\ndescription: Updated SOP.\n---\nSOP-EXACT-V2", encoding="utf-8"
    )
    guide.write_text("FILE-EXACT-V2", encoding="utf-8")
    provider = _Provider()
    monkeypatch.setattr("my_agent.composition.bootstrap.build_provider", lambda *_, **__: provider)
    reopened = await build_container(settings)
    try:
        reopened.runtime._context_compactor = _Compactor()
        idle = await reopened.service.follow_up(run_id, "idle", model="demo", instructions="")
        assert idle.state.status == RunStatus.COMPLETED
        first_context = provider.requests[0]
        assert summaries[-1].payload["recovery"]["ref"] in first_context.model_dump_json()
        assert "SOP-EXACT-V1" not in first_context.model_dump_json()
        assert "FILE-EXACT-V1" not in first_context.model_dump_json()
        assert not any(e.type == EventType.TOOL_PROPOSED for e in idle.events)
        resumed = await reopened.service.follow_up(run_id, "resume", model="demo", instructions="")
        assert resumed.state.status == RunStatus.COMPLETED, resumed.state.error
        assert [
            e.payload["call"]["name"] for e in resumed.events if e.type == EventType.TOOL_COMPLETED
        ] == ["tool_result_search", "tool_result_read"]
        rolled = [e async for e in reopened.service.stream_compact(run_id)]
        compacted = next(e for e in rolled if e.type == EventType.CONVERSATION_CONTEXT_COMPACTED)
        refs = [e["result_ref"] for e in compacted.payload["recovery_manifest"]["entries"]]
        assert first_refs <= set(refs)
        assert len(refs) == len(set(refs))
        assert not any(
            e["tool_name"].startswith("tool_result_")
            for e in compacted.payload["recovery_manifest"]["entries"]
        )
        # Cover the resume round too, so its explicitly reread body is summarized again.
        rolled_again = [e async for e in reopened.service.stream_compact(run_id)]
        second_summary = next(
            e for e in rolled_again if e.type == EventType.CONVERSATION_CONTEXT_COMPACTED
        )
        assert second_summary.payload["source"]["contains_summary"] is True
        second_refs = {
            e["result_ref"] for e in second_summary.payload["recovery_manifest"]["entries"]
        }
        assert second_refs == {
            e["result_ref"] for e in compacted.payload["recovery_manifest"]["entries"]
        }
        assert validate_conversation_events(await reopened.event_store.load_conversation(run_id))
    finally:
        await reopened.close()

    # A second restart must discover the new conversation-level index just as well.
    fresh_provider = _Provider()
    monkeypatch.setattr(
        "my_agent.composition.bootstrap.build_provider", lambda *_, **__: fresh_provider
    )
    third = await build_container(settings)
    try:
        resumed_again = await third.service.follow_up(
            run_id, "resume", model="demo", instructions=""
        )
        assert resumed_again.state.status == RunStatus.COMPLETED, resumed_again.state.error
        assert second_summary.payload["recovery"]["ref"] in (
            fresh_provider.requests[0].model_dump_json()
        )
        assert "SOP-EXACT-V1" not in fresh_provider.requests[0].model_dump_json()
        assert [
            e.payload["call"]["name"]
            for e in resumed_again.events
            if e.type == EventType.TOOL_COMPLETED
        ] == ["tool_result_search", "tool_result_read"]
    finally:
        await third.close()
