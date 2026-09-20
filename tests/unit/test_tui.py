from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from my_agent.apps.tui import TerminalAgent
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings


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
