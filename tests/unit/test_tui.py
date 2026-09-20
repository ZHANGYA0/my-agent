from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from my_agent.apps.tui import PromptToolkitTerminal, TerminalAgent
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem


class RecordingTerminal:
    def __init__(self) -> None:
        self.output: list[str] = []
        self.diffs: list[str] = []
        self.conversations: list[tuple[str, str, str, str]] = []

    async def read(self, prompt: str) -> str:
        del prompt
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    def write(self, value: str = "", *, end: str = "\n", style: str | None = None) -> None:
        del style
        self.output.append(value + end)

    def show_diff(self, diff: str) -> None:
        self.diffs.append(diff)

    def show_conversations(self, rows: list[tuple[str, str, str, str]]) -> None:
        self.conversations.extend(rows)


class FixedCompactor:
    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        return ContextCompactionResult(
            replacement=ModelInputItem.message("user", "summary"),
            summary={"facts": [item.content or "" for item in items]},
            prompt_version="test-v1",
            compactor="test",
        )


class WriteRecordingStream:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.flush_count = 0

    def write(self, value: str) -> int:
        self.parts.append(value)
        return len(value)

    def flush(self) -> None:
        self.flush_count += 1


class ConsoleRecordingStub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str | None, bool]] = []

    def print(
        self,
        value: str,
        *,
        end: str,
        style: str | None,
        markup: bool,
    ) -> None:
        self.calls.append((value, end, style, markup))


def test_prompt_toolkit_terminal_does_not_flush_partial_model_deltas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = WriteRecordingStream()
    console = ConsoleRecordingStub()
    terminal = object.__new__(PromptToolkitTerminal)
    cast(Any, terminal)._console = console
    monkeypatch.setattr(sys, "stdout", cast(Any, stream))

    terminal.write("Hi", end="")
    terminal.write(" there", end="")
    terminal.write()

    assert "".join(stream.parts) == "Hi there\n"
    assert stream.flush_count == 0
    assert console.calls == []

    terminal.write("run.completed", style="dim")
    assert console.calls == [("run.completed", "\n", "dim", False)]


@pytest.mark.asyncio
async def test_terminal_agent_streams_and_follows_up_without_http(tmp_path: Path) -> None:
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
        auto_approve_workspace_writes=False,
    )
    container = await build_container(settings)
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        container.service,
        terminal,
        container.observability,
        workspace=tmp_path,
        model=settings.resolved_model,
        instructions=settings.instructions,
    )
    try:
        await agent.handle_input("你好, 记住数字 42")
        summaries = await container.service.list_conversations()
        assert len(summaries) == 1
        assert summaries[0].message_count == 2

        await agent.handle_input("继续")
        view = await container.service.get_conversation(summaries[0].conversation_id)
        assert len(view.conversation.runs) == 2
        assert [message.role for message in view.conversation.messages] == [
            "user",
            "assistant",
            "user",
            "assistant",
        ]
        assert "run.completed" in "".join(terminal.output)
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_terminal_resume_lists_only_rebuildable_local_conversations(tmp_path: Path) -> None:
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
    )
    container = await build_container(settings)
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        container.service,
        terminal,
        container.observability,
        workspace=tmp_path,
        model=settings.resolved_model,
        instructions=settings.instructions,
    )
    try:
        await agent.handle_input("first local message")
        await agent.handle_input("/resume")
        assert len(terminal.conversations) == 1
        assert terminal.conversations[0][3] == "first local message"
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_manual_compact_appends_control_run_and_original_source_summary(
    tmp_path: Path,
) -> None:
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
        conversation_history_max_messages=1,
        conversation_summary_segment_messages=2,
    )
    container = await build_container(settings)
    try:
        cast(Any, container.runtime)._context_compactor = FixedCompactor()
        first = await container.service.start(
            "first", model="demo", instructions=settings.instructions
        )
        await container.service.follow_up(
            first.state.conversation_id or first.state.run_id,
            "second",
            model="demo",
            instructions=settings.instructions,
        )
        await container.service.compact(first.state.conversation_id or first.state.run_id)
        events = await container.event_store.load_conversation(
            first.state.conversation_id or first.state.run_id
        )
        compacted = [
            event
            for event in events
            if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
        ]
        assert len(compacted) == 1
        assert compacted[0].payload["source"]["contains_summary"] is False
        compact_run = next(
            event
            for event in events
            if event.type == EventType.RUN_STARTED
            and event.payload.get("operation") == "compact"
        )
        assert compact_run.payload["input"] == ""
    finally:
        await container.close()
