from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from prompt_toolkit.application.current import create_app_session
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import to_formatted_text
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput

from my_agent.apps.tui import PromptToolkitTerminal, TerminalAgent
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.context.protocol import ContextCompactionResult
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import (
    ActionPreview,
    ApprovalDecision,
    ApprovalScope,
    ModelInputItem,
    RiskLevel,
)
from my_agent.observability.protocol import NoopObservability


class RecordingTerminal:
    def __init__(self) -> None:
        self.output: list[str] = []
        self.diffs: list[str] = []
        self.conversations: list[tuple[str, str, str, str]] = []
        self.context: tuple[Path, str] | None = None
        self.conversation_id: UUID | None = None
        self.user_messages: list[str] = []
        self.usage = [0, 0]

    async def read(self, prompt: str) -> str:
        del prompt
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    def set_context(self, *, workspace: Path, model: str) -> None:
        self.context = (workspace, model)

    def set_conversation(self, conversation_id: UUID | None) -> None:
        self.conversation_id = conversation_id

    def add_usage(self, *, input_tokens: int, output_tokens: int) -> None:
        self.usage[0] += input_tokens
        self.usage[1] += output_tokens

    def write(self, value: str = "", *, end: str = "\n", style: str | None = None) -> None:
        del style
        self.output.append(value + end)

    def show_diff(self, diff: str) -> None:
        self.diffs.append(diff)

    def show_user_message(self, value: str) -> None:
        self.user_messages.append(value)

    def show_conversations(self, rows: list[tuple[str, str, str, str]]) -> None:
        self.conversations.extend(rows)


class SequencedTerminal(RecordingTerminal):
    def __init__(self, inputs: list[str]) -> None:
        super().__init__()
        self.inputs = inputs
        self.prompts: list[str] = []

    async def read(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.inputs.pop(0)


class FixedCompactor:
    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        return ContextCompactionResult(
            replacement=ModelInputItem.message("user", "summary"),
            summary={"facts": [item.content or "" for item in items]},
            prompt_version="test-v1",
            compactor="test",
        )


def test_prompt_toolkit_terminal_renders_partial_model_deltas_without_newline(
    tmp_path: Path,
) -> None:
    terminal = PromptToolkitTerminal(tmp_path)

    terminal.write("Hi", end="")
    terminal.write(" there", end="")

    assert cast(Any, terminal)._output_text == "Hi there"
    assert "".join(text for _, text in cast(Any, terminal)._output_fragments) == "Hi there"


def test_prompt_toolkit_terminal_renders_context_and_semantic_styles(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    terminal.set_context(workspace=tmp_path, model="deepseek-v4-pro")
    terminal.write("✓ Done", style="green")
    terminal.show_user_message("hello")
    terminal.add_usage(input_tokens=1_500, output_tokens=240)
    terminal.show_diff("@@ -1 +1 @@\n-old\n+new\n")

    footer = "".join(text for _, text in cast(Any, terminal)._footer_text())
    fragments = cast(Any, terminal)._output_fragments

    assert str(tmp_path)[:50] in footer
    assert "deepseek-v4-pro" in footer
    assert "↑1.5k ↓240" in footer
    assert ("class:success", "✓ Done\n") in fragments
    assert any(style == "class:user.message" and "hello" in text for style, text in fragments)
    assert ("class:error", "-old\n") in fragments
    assert ("class:success", "+new\n") in fragments


def test_reasoning_deltas_render_in_gray_distinct_from_assistant(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="safe",
    )
    run_id = uuid4()
    cast(Any, agent)._render_event(
        AgentEvent(
            run_id=run_id,
            sequence=1,
            type=EventType.MESSAGE_DELTA,
            payload={"delta": "let me think", "kind": "reasoning"},
        )
    )
    cast(Any, agent)._render_event(
        AgentEvent(
            run_id=run_id,
            sequence=2,
            type=EventType.MESSAGE_DELTA,
            payload={"delta": "answer"},
        )
    )

    fragments = cast(Any, terminal)._output_fragments
    reasoning_text = "".join(text for style, text in fragments if style == "class:reasoning")
    assistant_headers = [text for style, text in fragments if style == "class:assistant"]
    muted_headers = [text for style, text in fragments if style == "class:muted"]

    assert "let me think" in reasoning_text
    assert "answer" not in reasoning_text
    assert any("Reasoning" in text for text in muted_headers)
    assert any("Assistant" in text for text in assistant_headers)
    assert any(style == "" and "answer" in text for style, text in fragments)


def test_slash_opens_filtered_command_completions(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    completer = cast(Any, terminal)._input.buffer.completer

    all_commands = list(completer.get_completions(Document("/"), cast(Any, None)))
    filtered = list(completer.get_completions(Document("/res"), cast(Any, None)))

    assert len(all_commands) >= 10
    assert {item.text for item in filtered} == {"/resume"}
    assert filtered[0].display_meta_text == "List or restore conversations"


def test_output_follows_latest_without_application_scrollbar(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    for index in range(40):
        terminal.write(f"line {index}")

    last_line = cast(Any, terminal)._output_line_count() - 1
    assert cast(Any, terminal)._output_cursor_line == last_line
    assert not hasattr(terminal, "_scrollbar")


@pytest.mark.asyncio
async def test_completed_output_stays_in_terminal_scrollback(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    printed: list[str] = []

    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=DummyOutput()):
            await terminal.start()
            application = cast(Any, terminal)._application
            original = application.print_text

            def capture(text: Any, style: Any = None) -> None:
                printed.append("".join(part[1] for part in to_formatted_text(text)))
                original(text, style)

            application.print_text = capture
            terminal.write("keep me in scrollback")
            terminal.write("still streaming", end="")
            await cast(Any, terminal)._wait_for_scrollback_flush()

            live = cast(Any, terminal)._output_text
            committed = "".join(printed)
            assert "keep me in scrollback" not in live
            assert "still streaming" in live
            assert "keep me in scrollback" in committed
            assert committed.startswith("  ")
            assert not application.mouse_support()
            await terminal.stop()


@pytest.mark.asyncio
async def test_prompt_toolkit_terminal_layout_starts_headlessly(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    terminal.set_context(workspace=tmp_path, model="demo")

    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=DummyOutput()):
            await terminal.start()
            pipe_input.send_text("/")
            for _ in range(20):
                if cast(Any, terminal)._input.buffer.complete_state is not None:
                    break
                await asyncio.sleep(0.01)
            assert cast(Any, terminal)._input.buffer.complete_state is not None
            terminal.write("streaming", end="", style="assistant")
            await asyncio.sleep(0)
            await terminal.stop()


@pytest.mark.asyncio
async def test_prompt_toolkit_terminal_accepts_input_without_restarting_renderer(
    tmp_path: Path,
) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    input_buffer = cast(Any, terminal)._input.buffer
    input_buffer.text = "/steer shorter"

    input_buffer.validate_and_handle()

    assert await asyncio.wait_for(terminal.read("[running] > "), timeout=0.1) == ("/steer shorter")
    assert input_buffer.text == ""


@pytest.mark.asyncio
async def test_terminal_surfaces_stream_producer_failure_instead_of_waiting_forever(
    tmp_path: Path,
) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="safe",
    )

    async def broken_stream() -> Any:
        if False:
            yield None
        raise ValueError("approval scope is invalid")

    await asyncio.wait_for(cast(Any, agent)._consume_stream(broken_stream()), timeout=1.0)

    output = "".join(terminal.output)
    assert "运行失败: ValueError" in output
    assert "approval scope is invalid" not in output


@pytest.mark.asyncio
async def test_r2_approval_prompt_rejects_session_scope(tmp_path: Path) -> None:
    terminal = SequencedTerminal(["s", "o"])
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="safe",
    )
    preview = ActionPreview(
        summary="Run a command.",
        details={"risk_level": RiskLevel.R2_EXTERNAL_OR_COMMAND.value},
        action_digest="0" * 64,
    )

    decision, scope = await cast(Any, agent)._read_approval_choice(preview)

    assert decision == ApprovalDecision.APPROVE
    assert scope == ApprovalScope.ONCE
    assert terminal.prompts == [
        "approve once or deny? [o/d] ",
        "approve once or deny? [o/d] ",
    ]
    assert "请输入 o 或 d。" in "".join(terminal.output)


def test_tool_failure_renders_safe_structured_reason_without_raw_output(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="safe",
    )
    event = AgentEvent(
        run_id=uuid4(),
        sequence=1,
        type=EventType.TOOL_FAILED,
        payload={
            "call": {"call_id": "call-1", "name": "run_command", "arguments": {}},
            "output": "secret-token-must-not-render",
            "error_type": "FileNotFoundError",
            "error_summary": "The executable or file was not found.",
        },
    )

    cast(Any, agent)._render_event(event)

    output = "".join(terminal.output)
    assert "run_command failed: The executable or file was not found." in output
    assert "FileNotFoundError" in output
    assert "secret-token-must-not-render" not in output


def test_model_usage_updates_footer_projection(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="safe",
    )
    event = AgentEvent(
        run_id=uuid4(),
        sequence=1,
        type=EventType.MODEL_COMPLETED,
        payload={"usage": {"input_tokens": 1_250, "output_tokens": 80}},
    )

    cast(Any, agent)._render_event(event)

    assert terminal.usage == [1_250, 80]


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
        assert "✓ Done" in "".join(terminal.output)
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
        label = terminal.conversations[0][3]
        assert str(tmp_path) in label
        assert label.endswith(" · first local message")

        conversation_id = terminal.conversations[0][0]
        terminal.user_messages.clear()
        await agent.handle_input(f"/resume {conversation_id}")
        assert terminal.user_messages == ["first local message"]
        assert str(terminal.conversation_id) == conversation_id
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
            event for event in events if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
        ]
        assert len(compacted) == 1
        assert compacted[0].payload["source"]["contains_summary"] is False
        compact_run = next(
            event
            for event in events
            if event.type == EventType.RUN_STARTED and event.payload.get("operation") == "compact"
        )
        assert compact_run.payload["input"] == ""
    finally:
        await container.close()
