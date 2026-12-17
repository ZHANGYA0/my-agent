"""本地交互式终端 adapter。

TUI 只消费 :class:`AgentService` 的应用端口与 AgentEvent；它不直接调用 Provider、
Tool、数据库或 Runtime 实现，也不保存可影响恢复语义的第二份状态。
"""

# ruff: noqa: RUF001, RUF002

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from functools import partial
from pathlib import Path
from types import NotImplementedType
from typing import Any, ClassVar, NamedTuple, Protocol, cast
from urllib.parse import urlsplit
from uuid import UUID

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.data_structures import Point
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, has_completions, is_done
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.formatted_text.base import OneStyleAndTextTuple
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import ConditionalContainer, Dimension, HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl, UIContent
from prompt_toolkit.layout.menus import CompletionsMenuControl
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import TextArea

from my_agent.application.service import AgentService, ConversationSummary
from my_agent.application.workspace import workspace_binding_key
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import (
    ActionPreview,
    ApprovalDecision,
    ApprovalScope,
    ConversationToolGrant,
    RiskLevel,
    RunStatus,
    SessionPermissionLevel,
)
from my_agent.observability.protocol import Observability
from my_agent.observability.semantics import (
    ERROR_TYPE,
    TUI_SESSION_ENDED_METRIC,
    TUI_SESSION_STARTED_METRIC,
    TUI_TURN_FAILED_METRIC,
    TUI_TURN_SPAN,
)


def _conversation_label(item: ConversationSummary) -> str:
    """列表里标出会话所属目录, 并带上最近一条用户消息."""

    place = item.workspace_root or "Unknown workspace"
    if item.workspace_path not in {"", "."}:
        place = f"{place}/{item.workspace_path}"
    if item.preview:
        return f"{place} · {item.preview}"
    return place


class TerminalPort(Protocol):
    """TUI 控制器需要的最小终端端口，便于无伪终端的确定性测试。"""

    async def read(self, prompt: str) -> str: ...

    def set_context(self, *, workspace: Path, model: str) -> None: ...

    def set_conversation(self, conversation_id: UUID | None) -> None: ...

    def add_usage(self, *, input_tokens: int, output_tokens: int) -> None: ...

    def write(self, value: str = "", *, end: str = "\n", style: str | None = None) -> None: ...

    def stream_answer(self, delta: str) -> None: ...

    def finish_answer(self, content: str | None = None) -> bool: ...

    def update_tool(self, key: str, value: str, *, style: str) -> None: ...

    def show_user_message(self, value: str) -> None: ...

    def show_diff(self, diff: str) -> None: ...

    async def choose_conversation(
        self,
        rows: list[tuple[str, str, str, str]],
        current: UUID | None,
    ) -> UUID | None: ...

    async def choose_model(
        self,
        models: tuple[ModelOption, ...],
        current: ModelOption | None,
    ) -> ModelOption | None: ...

    async def choose_permission(
        self,
        options: tuple[tuple[str, str], ...],
        *,
        title: str,
        current: str | None = None,
    ) -> str | None: ...

    def set_permission_level(self, level: SessionPermissionLevel) -> None: ...

    def set_model_names(self, names: Iterable[str]) -> None: ...


class _SlashCommand(NamedTuple):
    name: str
    description: str


class ModelOption(NamedTuple):
    """Public model identifiers for the UI; credentials stay in composition."""

    provider: str
    model: str


class ModelBinding(NamedTuple):
    """An assembled application binding selected by the composition layer."""

    service: AgentService
    observability: Observability


class _PickerOption(NamedTuple):
    value: ModelOption | UUID | str
    label: str


_SLASH_COMMANDS = (
    _SlashCommand("/settings", "Open settings menu"),
    _SlashCommand("/permissions", "Manage session permissions"),
    _SlashCommand("/new", "Start a new conversation"),
    _SlashCommand("/resume", "List or restore conversations"),
    _SlashCommand("/model", "Choose a model from the configured providers"),
    _SlashCommand("/compact", "Compact older conversation context"),
    _SlashCommand("/retry", "Retry the latest run"),
    _SlashCommand("/recover", "Recover an interrupted run"),
    _SlashCommand("/undo", "Hide the latest message from context"),
    _SlashCommand("/cancel", "Cancel the active run"),
    _SlashCommand("/steer", "Redirect the active run"),
    _SlashCommand("/help", "Show commands and shortcuts"),
    _SlashCommand("/exit", "Exit my-agent"),
)


class _SlashCommandCompleter(Completer):
    """在输入以 / 开头时显示可过滤的命令菜单。"""

    def __init__(self, model_names: Iterable[str] = ()) -> None:
        self._model_names = tuple(model_names)

    def get_completions(self, document: Document, complete_event: object) -> Iterable[Completion]:
        del complete_event
        text = document.text_before_cursor
        if text.startswith("/model "):
            query = text.removeprefix("/model ")
            if "\n" not in query:
                for model in self._model_names:
                    if query.casefold() in model.casefold():
                        yield Completion(model, start_position=-len(query))
            return
        settings = text.startswith("/settings ")
        query = text.removeprefix("/settings ") if settings else text
        if (not settings and not query.startswith("/")) or " " in query or "\n" in query:
            return
        query = query.casefold()
        for command in _SLASH_COMMANDS:
            if settings and command.name not in {"/model", "/permissions"}:
                continue
            if query in command.name.casefold():
                yield Completion(
                    command.name,
                    start_position=-len(text),
                    display=command.name,
                    display_meta=command.description,
                )


def _move_completion(buffer: Buffer, step: int) -> None:
    state = buffer.complete_state
    if state is None or not state.completions:
        return
    if state.original_document.text in {"/", "/settings "}:
        # The menu highlights row zero even before prompt_toolkit selects a completion.
        index = (state.complete_index or 0) + step
        buffer.go_to_completion(index % len(state.completions))
    elif step > 0:
        buffer.complete_next()
    else:
        buffer.complete_previous()


class _CommandMenu(ConditionalContainer):
    _VISIBLE_ROWS = 5

    def __init__(self) -> None:
        super().__init__(
            HSplit(
                [
                    Window(
                        content=_CommandMenuControl(),
                        height=Dimension(max=self._VISIBLE_ROWS),
                        allow_scroll_beyond_bottom=False,
                    ),
                    ConditionalContainer(
                        Window(FormattedTextControl(self._position_text), height=1),
                        filter=Condition(self._has_more_rows),
                    ),
                ]
            ),
            filter=has_completions & ~is_done,
        )

    def _has_more_rows(self) -> bool:
        state = get_app().current_buffer.complete_state
        return state is not None and len(state.completions) > self._VISIBLE_ROWS

    def _position_text(self) -> StyleAndTextTuples:
        state = get_app().current_buffer.complete_state
        if state is None:
            return []
        return [
            (
                "class:command-menu.description",
                f"  ({(state.complete_index or 0) + 1}/{len(state.completions)})",
            )
        ]


class _CommandMenuControl(CompletionsMenuControl):
    """Reuse completion navigation and mouse handling with plain text rows."""

    def create_content(self, width: int, height: int) -> UIContent:
        state = get_app().current_buffer.complete_state
        if state is None or not state.completions:
            return UIContent()
        completions = state.completions
        selected = state.complete_index or 0
        # Align descriptions and give the name column more room on wide terminals.
        name_width = max(get_cwidth(item.display_text) for item in completions)
        description_column = max(name_width + 4, width // 4)

        def get_line(index: int) -> StyleAndTextTuples:
            item = completions[index]
            active = index == selected
            style = "class:command-menu.selected" if active else "class:command-menu"
            name = f"{'→ ' if active else '  '}{item.display_text}"
            row: StyleAndTextTuples = [(style, _truncate_display(name, width))]
            if item.display_meta_text and description_column < width:
                row.extend(
                    [
                        ("", " " * (description_column - get_cwidth(name))),
                        (
                            style if active else "class:command-menu.description",
                            _truncate_display(item.display_meta_text, width - description_column),
                        ),
                    ]
                )
            return row

        return UIContent(
            get_line=get_line,
            line_count=len(completions),
            cursor_position=Point(x=0, y=selected),
            show_cursor=False,
        )


class _HistoryWindow(Window):
    """Own transcript scrolling instead of moving the editor or terminal scrollback."""

    def __init__(
        self,
        *,
        on_scroll: Callable[[int], None],
        scroll_position: Callable[[UIContent, int, int], Point | None],
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._on_scroll = on_scroll
        self._scroll_position = scroll_position

    def _mouse_handler(self, mouse_event: MouseEvent) -> NotImplementedType | None:
        if mouse_event.event_type == MouseEventType.SCROLL_UP:
            self._on_scroll(-1)
            return None
        if mouse_event.event_type == MouseEventType.SCROLL_DOWN:
            self._on_scroll(1)
            return None
        return NotImplemented

    def _scroll_when_linewrapping(self, ui_content: UIContent, width: int, height: int) -> None:
        position = self._scroll_position(ui_content, width, height)
        if position is None:
            super()._scroll_when_linewrapping(ui_content, width, height)
        else:
            self.horizontal_scroll = 0
            self.vertical_scroll = position.y
            self.vertical_scroll_2 = position.x


class PromptToolkitTerminal:
    """由单个 Prompt Toolkit 应用协调输入和增量输出的终端实现。"""

    _MAX_OUTPUT_CHARS = 250_000
    _STYLE_ALIASES: ClassVar[dict[str, str]] = {
        "bold": "class:accent.bold",
        "dim": "class:muted",
        "yellow": "class:warning",
        "green": "class:success",
        "red": "class:error",
        "reasoning": "class:reasoning",
    }

    def __init__(self, state_dir: Path, *, model_names: Iterable[str] = ()) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        self._inputs: asyncio.Queue[str] = asyncio.Queue()
        self._prompt = "❯ "
        self._workspace = ""
        self._model = ""
        self._model_names = tuple(model_names)
        self._status = "● Ready"
        self._permission_level = SessionPermissionLevel.DEFAULT
        self._conversation_id: UUID | None = None
        self._input_tokens = 0
        self._output_tokens = 0
        self._output_text = ""
        self._output_fragments: StyleAndTextTuples = []
        self._tool_rows: dict[str, OneStyleAndTextTuple] = {}
        self._answer_draft = ""
        self._answer_layout: tuple[str, int, StyleAndTextTuples] | None = None
        self._output_cursor_line = 0
        self._output_scroll_wrap = 0
        self._follow_output = True
        self._pending_scrollback: StyleAndTextTuples = []
        self._has_scrollback = False
        self._scrollback_flush_scheduled = False
        self._scrollback_flush_task: asyncio.Task[None] | None = None
        self._picker_future: asyncio.Future[ModelOption | UUID | str | None] | None = None
        self._picker_options: tuple[_PickerOption, ...] = ()
        self._picker_current: ModelOption | UUID | str | None = None
        self._picker_title = ""
        self._picker_index = 0
        self._picker_control = FormattedTextControl(
            self._picker_text,
            focusable=True,
            show_cursor=False,
            get_cursor_position=lambda: Point(x=0, y=self._picker_index),
        )
        self._picker_window = Window(
            content=self._picker_control,
            height=lambda: (
                Dimension.exact(len(self._picker_options))
                if self._status == "◆ Approval"
                else Dimension(min=1)
            ),
            wrap_lines=False,
            allow_scroll_beyond_bottom=False,
        )
        self._picker_panel = ConditionalContainer(
            HSplit(
                [
                    Window(
                        FormattedTextControl(lambda: self._picker_title),
                        height=1,
                        style="class:command-menu.description",
                    ),
                    self._picker_window,
                    Window(
                        FormattedTextControl(self._picker_help),
                        height=1,
                        style="class:command-menu.description",
                    ),
                ]
            ),
            filter=Condition(lambda: self._picker_future is not None),
        )
        self._output_control = FormattedTextControl(
            self._output_formatted_text,
            focusable=False,
            show_cursor=False,
            get_cursor_position=self._output_cursor_position,
        )
        self._output = _HistoryWindow(
            on_scroll=lambda direction: self._scroll_output(direction, lines=3),
            scroll_position=self._output_scroll_position,
            content=self._output_control,
            wrap_lines=True,
            height=Dimension(min=1),
            dont_extend_height=False,
            style="class:output",
            get_line_prefix=self._output_line_prefix,
        )
        self._input = TextArea(
            text="",
            multiline=True,
            prompt=lambda: self._prompt,
            history=FileHistory(str(state_dir / "history")),
            completer=_SlashCommandCompleter(self._model_names),
            complete_while_typing=True,
            accept_handler=self._accept_input,
            style="class:input",
            # Let the control measure both explicit and visually wrapped lines.
            height=Dimension(min=1, max=6),
            wrap_lines=True,
            dont_extend_height=True,
        )
        self._footer = FormattedTextControl(self._footer_text)
        bindings = KeyBindings()

        @bindings.add("f2", eager=True)
        def _permissions(_event: object) -> None:
            if self._picker_future is None and self._status == "● Ready":
                self._inputs.put_nowait("/permissions")

        @bindings.add("c-c")
        def _cancel_or_clear_input(_event: object) -> None:
            if self._picker_future is not None:
                self._finish_pick(None)
                return
            self._input.buffer.reset()
            value = "/cancel" if self._status == "● Working" else ""
            if value:
                self._inputs.put_nowait(value)

        @bindings.add("c-d")
        def _exit(_event: object) -> None:
            self._finish_pick(None)
            self._inputs.put_nowait("/exit")

        @bindings.add(
            "escape", eager=True, filter=Condition(lambda: self._picker_future is not None)
        )
        def _cancel_model_pick(_event: object) -> None:
            self._finish_pick(None)

        @bindings.add("tab", eager=True, filter=Condition(lambda: self._picker_future is not None))
        def _next_model(_event: object) -> None:
            self._move_pick(1)

        @bindings.add(
            "s-tab", eager=True, filter=Condition(lambda: self._picker_future is not None)
        )
        def _previous_model(_event: object) -> None:
            self._move_pick(-1)

        @bindings.add("pageup", eager=True)
        def _previous_output_page(_event: Any) -> None:
            if self._picker_future is not None and self._status != "◆ Approval":
                self._move_pick(-8)
            else:
                self._scroll_output(-1)

        @bindings.add("pagedown", eager=True)
        def _next_output_page(_event: Any) -> None:
            if self._picker_future is not None and self._status != "◆ Approval":
                self._move_pick(8)
            else:
                self._scroll_output(1)

        @bindings.add("c-end", eager=True)
        def _latest_output(_event: Any) -> None:
            self._follow_output = True
            self._output_cursor_line = self._output_line_count() - 1
            self._output_scroll_wrap = 0
            if self._application is not None:
                self._application.invalidate()

        @bindings.add("enter", eager=True)
        def _submit(event: Any) -> None:
            if self._picker_future is not None:
                self._finish_pick(self._picker_options[self._picker_index].value)
                return
            if event.app.layout.has_focus(self._input):
                buffer = self._input.buffer
                completion_state = buffer.complete_state
                argument = buffer.text.removeprefix("/model ")
                exact_model = buffer.text.startswith("/model ") and any(
                    argument in {name, name.partition("/")[2]} for name in self._model_names
                )
                if (
                    completion_state is not None
                    and buffer.text not in {command.name for command in _SLASH_COMMANDS}
                    and buffer.text.strip() != "/model"
                    and (not exact_model or completion_state.current_completion is not None)
                ):
                    completion = (
                        completion_state.current_completion or completion_state.completions[0]
                    )
                    buffer.apply_completion(completion)
                buffer.validate_and_handle()

        @bindings.add("escape", "enter", eager=True)
        @bindings.add("c-j", eager=True)
        def _newline(event: Any) -> None:
            if event.app.layout.has_focus(self._input):
                event.current_buffer.insert_text("\n")

        @bindings.add("up", eager=True)
        def _history_or_up(event: Any) -> None:
            if self._picker_future is not None:
                self._move_pick(-1)
                return
            buffer = event.current_buffer
            if buffer.complete_state is not None:
                _move_completion(buffer, -1)
            elif buffer.document.cursor_position_row == 0:
                buffer.history_backward()
            else:
                buffer.cursor_up()

        @bindings.add("down", eager=True)
        def _history_or_down(event: Any) -> None:
            if self._picker_future is not None:
                self._move_pick(1)
                return
            buffer = event.current_buffer
            if buffer.complete_state is not None:
                _move_completion(buffer, 1)
            elif buffer.document.cursor_position_row == buffer.document.line_count - 1:
                buffer.history_forward()
            else:
                buffer.cursor_down()

        self._bindings = bindings
        self._style = Style.from_dict(
            {
                "output": "#c0caf5",
                "output.gutter": "#3b4261",
                "input": "bg:#11121a #c0caf5",
                "input.border": "#bb9af7",
                "footer": "#565f89",
                "footer.status": "#7aa2f7",
                "footer.running": "#e0af68",
                "footer.approval": "#e0af68",
                "user.message": "bg:#363646 #f2f2f3",
                "accent.bold": "#7dcfff bold",
                "muted": "#565f89",
                "warning": "#e0af68",
                "success": "#9ece6a",
                "error": "#f7768e",
                "reasoning": "#737aa2",
                "separator": "#3b4261",
                "command-menu": "#c0caf5",
                "command-menu.selected": "#bb9af7",
                "command-menu.description": "#909ab8",
            }
        )
        self._application: Application[None] | None = None
        self._application_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """启动唯一的终端渲染循环。"""

        if self._application_task is not None:
            return
        body = HSplit(
            [
                ConditionalContainer(
                    self._output,
                    filter=Condition(
                        lambda: self._picker_future is None or self._status == "◆ Approval"
                    ),
                ),
                self._picker_panel,
                Window(height=1, char="─", style="class:input.border"),
                self._input,
                Window(height=1, char="─", style="class:input.border"),
                _CommandMenu(),
                Window(content=self._footer, height=2, style="class:footer"),
            ]
        )
        application: Application[None] = Application(
            layout=Layout(body, focused_element=self._input),
            key_bindings=self._bindings,
            style=self._style,
            full_screen=True,
            mouse_support=True,
            erase_when_done=False,
            min_redraw_interval=0.03,
            max_render_postpone_time=0.05,
        )
        self._application = application
        self._application_task = asyncio.create_task(application.run_async())
        while not application.is_running:
            if self._application_task.done():
                await self._application_task
                raise RuntimeError("terminal application stopped during startup")
            await asyncio.sleep(0)
        self._commit_completed_live_output()

    async def stop(self) -> None:
        """结束全屏渲染并恢复启动前的终端。"""

        self._finish_pick(None)

        await self._wait_for_scrollback_flush()
        task = self._application_task
        if task is None:
            return
        application = self._application
        if application is not None and application.is_running:
            application.exit()
        await task
        self._application_task = None
        self._application = None

    async def read(self, prompt: str) -> str:
        running = prompt.startswith("[running]")
        self._prompt = "↳ " if running else "❯ "
        self._status = "● Working" if running else "● Ready"
        if self._application is not None:
            self._application.invalidate()
        return await self._inputs.get()

    def set_context(self, *, workspace: Path, model: str) -> None:
        self._workspace = str(workspace)
        self._model = model
        if self._application is not None:
            self._application.invalidate()

    def set_conversation(self, conversation_id: UUID | None) -> None:
        if conversation_id is None or (
            self._conversation_id is not None and conversation_id != self._conversation_id
        ):
            self._input_tokens = 0
            self._output_tokens = 0
        self._conversation_id = conversation_id
        if self._application is not None:
            self._application.invalidate()

    def add_usage(self, *, input_tokens: int, output_tokens: int) -> None:
        self._input_tokens += max(0, input_tokens)
        self._output_tokens += max(0, output_tokens)
        if self._application is not None:
            self._application.invalidate()

    def write(self, value: str = "", *, end: str = "\n", style: str | None = None) -> None:
        output_style = self._STYLE_ALIASES.get(style or "", "")
        self._append_output(value + end, output_style)

    def stream_answer(self, delta: str) -> None:
        self._answer_draft = (self._answer_draft + _answer_display_text(delta))[
            -self._MAX_OUTPUT_CHARS :
        ]
        # Repaint requests coalesce, so several deltas can share one layout pass.
        if self._application is not None:
            self._application.invalidate()

    def finish_answer(self, content: str | None = None) -> bool:
        draft = self._answer_draft
        fragments = self._render_answer(draft if content is None else content)
        self._answer_draft = ""
        self._answer_layout = None
        if fragments:
            self._append_fragments(fragments)
        return bool(draft)

    def _render_answer(self, content: str) -> StyleAndTextTuples:
        if not content:
            return []
        width = self._terminal_width() - 3
        layout = self._answer_layout
        if layout is None or layout[0] != content or layout[1] != width:
            layout = (content, width, _markdown_fragments(content, width))
            self._answer_layout = layout
        return layout[2]

    def update_tool(self, key: str, value: str, *, style: str) -> None:
        row = (self._STYLE_ALIASES.get(style, ""), value + "\n")
        previous = self._tool_rows.get(key)
        self._tool_rows[key] = row
        for index, fragment in enumerate(self._output_fragments):
            if fragment is previous:
                self._output_fragments[index] = row
                self._output_text = "".join(part[1] for part in self._output_fragments)
                self._append_fragments([])
                return
        self._append_fragments([row])

    def show_user_message(self, value: str) -> None:
        self._tool_rows.clear()
        width = max(20, self._terminal_width() - 3)
        if self._output_text:
            if not self._output_text.endswith("\n\n"):
                self._append_output("\n")
        elif self._has_scrollback:
            self._append_output("\n")
        for line in _wrap_display_lines(value, width - 2):
            padding = " " * max(0, width - get_cwidth(line) - 1)
            self._append_output(f" {line}{padding}\n", "class:user.message")
        self._append_output("\n")

    def show_diff(self, diff: str) -> None:
        self._append_output("Proposed change\n", "class:warning")
        for line in (diff or "(empty diff)").splitlines(keepends=True):
            style = ""
            if line.startswith("+") and not line.startswith("+++"):
                style = "class:success"
            elif line.startswith("-") and not line.startswith("---"):
                style = "class:error"
            elif line.startswith("@@"):
                style = "class:accent.bold"
            self._append_output(line, style)
        if diff and not diff.endswith("\n"):
            self._append_output("\n")

    async def choose_conversation(
        self,
        rows: list[tuple[str, str, str, str]],
        current: UUID | None,
    ) -> UUID | None:
        options = tuple(
            _PickerOption(UUID(conversation), f"{preview}  · {model}  · {conversation[:8]}")
            for conversation, _status, model, preview in rows
        )
        selected = await self._choose(options, current, title="Resume a conversation")
        return selected if isinstance(selected, UUID) else None

    def set_model_names(self, names: Iterable[str]) -> None:
        self._model_names = tuple(names)
        self._input.buffer.completer = _SlashCommandCompleter(self._model_names)

    async def choose_model(
        self,
        models: tuple[ModelOption, ...],
        current: ModelOption | None,
    ) -> ModelOption | None:
        options = tuple(_PickerOption(model, f"{model.provider}/{model.model}") for model in models)
        selected = await self._choose(options, current, title="Choose a model")
        return selected if isinstance(selected, ModelOption) else None

    def set_permission_level(self, level: SessionPermissionLevel) -> None:
        self._permission_level = level
        if self._application is not None:
            self._application.invalidate()

    async def choose_permission(
        self,
        options: tuple[tuple[str, str], ...],
        *,
        title: str,
        current: str | None = None,
    ) -> str | None:
        if current is None:
            self._status = "◆ Approval"
            self._follow_output = True
        try:
            items = tuple(_PickerOption(key, label) for key, label in options)
            selected = await self._choose(items, current, title=title)
            return selected if isinstance(selected, str) else None
        finally:
            self._status = "● Ready"

    async def _choose(
        self,
        options: tuple[_PickerOption, ...],
        current: ModelOption | UUID | str | None,
        *,
        title: str,
    ) -> ModelOption | UUID | str | None:
        if not options:
            return None
        application = self._application
        if application is None or not application.is_running:
            raise RuntimeError("Start the terminal before opening a selection menu.")
        if self._picker_future is not None:
            raise RuntimeError("A selection menu is already open.")
        self._picker_options = options
        self._picker_current = current
        self._picker_title = title
        self._picker_index = next(
            (index for index, option in enumerate(options) if option.value == current), 0
        )
        self._input.buffer.cancel_completion()
        future: asyncio.Future[ModelOption | UUID | str | None] = (
            asyncio.get_running_loop().create_future()
        )
        self._picker_future = future
        application.layout.focus(self._picker_control)
        application.invalidate()
        try:
            return await future
        finally:
            self._picker_future = None
            self._picker_options = ()
            application.layout.focus(self._input)
            application.invalidate()

    def _move_pick(self, delta: int) -> None:
        self._picker_index = max(0, min(len(self._picker_options) - 1, self._picker_index + delta))
        if self._application is not None:
            self._application.invalidate()

    def _finish_pick(self, option: ModelOption | UUID | str | None) -> None:
        if self._picker_future is not None and not self._picker_future.done():
            self._picker_future.set_result(option)

    def _picker_text(self) -> StyleAndTextTuples:
        result: StyleAndTextTuples = []
        for index, option in enumerate(self._picker_options):
            selected = index == self._picker_index
            prefix = "→" if selected else " "
            marker = "*" if option.value == self._picker_current else " "
            style = "class:command-menu.selected" if selected else "class:command-menu"
            label = " ".join(option.label.split())
            result.append(
                (style, _truncate_display(f"{prefix} {marker} {label}", self._terminal_width() - 2))
            )
            if index + 1 < len(self._picker_options):
                result.append(("", "\n"))
        return result

    def _picker_help(self) -> str:
        if self._status == "◆ Approval":
            return "  ↑/↓ Select · Enter Confirm · Esc Deny · PgUp/PgDn Scroll preview"
        return (
            f"  ({self._picker_index + 1}/{len(self._picker_options)}) "
            "↑/↓ Select · Enter Confirm · Esc Back · * Current"
        )

    def _accept_input(self, buffer: Buffer) -> bool:
        if buffer.text.strip() == "/settings":
            buffer.document = Document("/settings ", len("/settings "))
            buffer.start_completion()
            return True
        self._inputs.put_nowait(buffer.text)
        return False

    def _footer_text(self) -> StyleAndTextTuples:
        width = self._terminal_width()
        workspace = _truncate_display(self._workspace or "initializing…", width)
        session = (
            f" • {str(self._conversation_id)[:8]}" if self._conversation_id is not None else ""
        )
        first_line = _truncate_display(f"{workspace}{session}", width)
        running = self._status == "● Working"
        approving = self._status == "◆ Approval"
        usage = f"↑{_format_tokens(self._input_tokens)} ↓{_format_tokens(self._output_tokens)}"
        if running:
            status_style = "class:footer.running"
            status = "● Working · /cancel /steer"
        elif approving:
            status_style = "class:footer.approval"
            status = "◆ Awaiting approval"
        else:
            status_style = "class:footer.status"
            status = f"{self._status} · / Menu"
        if self._permission_level != SessionPermissionLevel.DEFAULT:
            status += f" · {_LEVEL_NAMES[self._permission_level]}"
        if not self._follow_output:
            status += " · ↑ History"
        left = f"{usage}  {status}"
        model = self._model or "starting…"
        available = max(0, width - get_cwidth(left) - 2)
        model = _truncate_display(model, available)
        padding = " " * max(2, width - get_cwidth(left) - get_cwidth(model))
        return [
            ("class:footer", first_line),
            ("", "\n"),
            ("class:footer", f"{usage}  "),
            (status_style, status),
            ("class:footer", padding),
            ("class:footer", model),
        ]

    def _terminal_width(self) -> int:
        if self._application is None:
            return 100
        return max(20, self._application.output.get_size().columns)

    def _output_cursor_position(self) -> Point:
        if not self._follow_output:
            return Point(x=0, y=self._output_cursor_line)
        if self._render_answer(self._answer_draft):
            # Rendered Markdown ends with a line break.
            return Point(x=0, y=self._output_line_count() - 1)
        return Point(
            x=len(self._output_text.rsplit("\n", 1)[-1]),
            y=self._output_line_count() - 1,
        )

    @staticmethod
    def _output_line_prefix(_line: int, _wrap: int) -> StyleAndTextTuples:
        return [("class:output.gutter", "  ")]

    def _output_formatted_text(self) -> StyleAndTextTuples:
        if self._answer_draft:
            return [*self._output_fragments, *self._render_answer(self._answer_draft)]
        return self._output_fragments

    def _output_line_count(self) -> int:
        answer_lines = sum(
            fragment[1] == "\n" for fragment in self._render_answer(self._answer_draft)
        )
        return self._output_text.count("\n") + answer_lines + 1

    def _append_output(self, value: str, style: str = "") -> None:
        self._append_fragments([(style, value)])

    def _append_fragments(self, fragments: StyleAndTextTuples) -> None:
        self._output_text += "".join(fragment[1] for fragment in fragments)
        self._output_fragments.extend(fragments)
        self._commit_completed_live_output()
        if len(self._output_text) > self._MAX_OUTPUT_CHARS:
            excess = len(self._output_text) - self._MAX_OUTPUT_CHARS
            removed_lines = self._output_text[:excess].count("\n")
            self._output_cursor_line = max(0, self._output_cursor_line - removed_lines)
            self._output_text = self._output_text[excess:]
            while excess > 0 and self._output_fragments:
                fragment = self._output_fragments[0]
                text = fragment[1]
                if len(text) <= excess:
                    excess -= len(text)
                    self._output_fragments.pop(0)
                else:
                    self._output_fragments[0] = _slice_fragment(fragment, slice(excess, None))
                    excess = 0
        self._refresh_output()

    def _refresh_output(self) -> None:
        if self._follow_output:
            self._output_cursor_line = self._output_line_count() - 1
        if self._application is not None:
            self._application.invalidate()

    def _output_scroll_position(self, content: UIContent, width: int, height: int) -> Point | None:
        if self._follow_output or width <= 2:
            return None
        heights = [
            content.get_height_for_line(line, width, self._output.get_line_prefix)
            for line in range(content.line_count)
        ]
        line = min(self._output_cursor_line, len(heights) - 1)
        top = sum(heights[:line]) + min(self._output_scroll_wrap, heights[line] - 1)
        bottom = max(0, sum(heights) - height)
        position = self._output_position_for_row(min(top, bottom), heights)
        self._follow_output = top >= bottom
        self._output_cursor_line = (
            self._output_line_count() - 1 if self._follow_output else position.y
        )
        self._output_scroll_wrap = position.x
        return position

    @staticmethod
    def _output_position_for_row(row: int, heights: list[int]) -> Point:
        for line, height in enumerate(heights):
            if row < height:
                return Point(x=row, y=line)
            row -= height
        return Point(x=0, y=max(0, len(heights) - 1))

    def _scroll_output(self, direction: int, *, lines: int | None = None) -> None:
        if self._follow_output and direction > 0:
            return
        info = self._output.render_info
        if info is None or info.window_width <= 2:
            return
        heights = [info.get_height_for_line(line) for line in range(info.ui_content.line_count)]
        line = info.vertical_scroll if self._follow_output else self._output_cursor_line
        line = min(line, len(heights) - 1)
        wrap = self._output.vertical_scroll_2 if self._follow_output else self._output_scroll_wrap
        top = sum(heights[:line]) + wrap
        bottom = max(0, sum(heights) - info.window_height)
        step = lines if lines is not None else max(1, info.window_height - 1)
        target = max(0, min(bottom, top + direction * step))
        position = self._output_position_for_row(target, heights)
        self._follow_output = target == bottom
        self._output_cursor_line = (
            self._output_line_count() - 1 if self._follow_output else position.y
        )
        self._output_scroll_wrap = position.x
        if self._application is not None:
            self._application.invalidate()

    def _application_is_running(self) -> bool:
        application = self._application
        return application is not None and application.is_running

    def _commit_completed_live_output(self) -> None:
        if not self._application_is_running():
            return
        if self._application is not None and self._application.full_screen:
            # Fullscreen owns its message viewport; external prints would clear it.
            return
        completed = self._take_completed_output()
        if not completed:
            return
        self._pending_scrollback.extend(completed)
        self._schedule_scrollback_flush()

    def _take_completed_output(self) -> StyleAndTextTuples:
        last_newline = self._output_text.rfind("\n")
        if last_newline < 0:
            return []
        completed_len = last_newline + 1
        completed: StyleAndTextTuples = []
        remaining: StyleAndTextTuples = []
        consumed = 0
        for fragment in self._output_fragments:
            text = fragment[1]
            if consumed >= completed_len:
                remaining.append(fragment)
                continue
            take = completed_len - consumed
            if len(text) <= take:
                completed.append(fragment)
                consumed += len(text)
            else:
                completed.append(_slice_fragment(fragment, slice(take)))
                remaining.append(_slice_fragment(fragment, slice(take, None)))
                consumed += take
        self._output_fragments = remaining
        self._output_text = self._output_text[completed_len:]
        self._output_cursor_line = self._output_line_count() - 1
        return completed

    def _schedule_scrollback_flush(self) -> None:
        if self._scrollback_flush_scheduled or not self._pending_scrollback:
            return
        if not self._application_is_running():
            return
        self._scrollback_flush_scheduled = True
        self._scrollback_flush_task = asyncio.get_running_loop().create_task(
            self._flush_scrollback()
        )

    async def _wait_for_scrollback_flush(self) -> None:
        while self._pending_scrollback or self._scrollback_flush_scheduled:
            if self._pending_scrollback and not self._scrollback_flush_scheduled:
                self._schedule_scrollback_flush()
            task = self._scrollback_flush_task
            if task is None:
                break
            await task

    async def _flush_scrollback(self) -> None:
        try:
            while self._pending_scrollback:
                if not self._application_is_running():
                    self._restore_live_output(self._pending_scrollback)
                    self._pending_scrollback = []
                    return
                pending = self._pending_scrollback
                self._pending_scrollback = []
                try:
                    await self._print_scrollback(pending)
                    self._has_scrollback = True
                except Exception:
                    self._restore_live_output(pending)
                    return
        finally:
            self._scrollback_flush_scheduled = False
            if self._pending_scrollback and self._application_is_running():
                self._schedule_scrollback_flush()

    async def _print_scrollback(self, fragments: StyleAndTextTuples) -> None:
        application = self._application
        if application is None or not application.is_running:
            self._restore_live_output(fragments)
            return
        formatted = _scrollback_formatted_text(fragments)
        renderer_app = cast(Any, application)
        if application.output.responds_to_cpr:
            await application.renderer.wait_for_cpr_responses()
        renderer_app._running_in_terminal = True
        try:
            application.renderer.erase()
            application.print_text(formatted)
        finally:
            renderer_app._running_in_terminal = False
            application.renderer.reset()
            renderer_app._request_absolute_cursor_position()
            renderer_app._redraw()

    def _restore_live_output(self, fragments: StyleAndTextTuples) -> None:
        self._output_fragments = fragments + self._output_fragments
        self._output_text = "".join(fragment[1] for fragment in self._output_fragments)
        self._output_cursor_line = self._output_line_count() - 1
        if self._application is not None:
            self._application.invalidate()


_LEVEL_NAMES = {
    SessionPermissionLevel.DEFAULT: "Default",
    SessionPermissionLevel.TRUSTED: "Auto-approve R1",
    SessionPermissionLevel.FULL: "Auto-approve R1/R2",
}


class TerminalAgent:
    """把终端输入映射为应用用例，并将事实事件渲染为交互投影。"""

    def __init__(
        self,
        service: AgentService,
        terminal: TerminalPort,
        observability: Observability,
        *,
        workspace: Path,
        model: str,
        instructions: str,
        provider: str | None = None,
        models: tuple[ModelOption, ...] = (),
        select_model: Callable[[ModelOption], Awaitable[ModelBinding]] | None = None,
    ) -> None:
        self._service = service
        self._terminal = terminal
        self._observability = observability
        self._workspace = workspace.resolve()
        self._model = model
        self._provider = provider
        self._models = models
        self._select_model = select_model
        self._instructions = instructions
        self._permission_level = SessionPermissionLevel.DEFAULT
        self._conversation_id: UUID | None = None
        self._latest_run_id: UUID | None = None
        self._active_run_id: UUID | None = None
        self._saw_reasoning = False
        self._reasoning_open = False
        self._reasoning_pending = ""
        self._latest_model_failure: AgentEvent | None = None
        self._exit_requested = False

    async def run(self) -> None:
        """运行单个本地 TUI session；关闭后全部可恢复状态仍来自事件库。"""

        label = f"{self._provider}/{self._model}" if self._provider else self._model
        self._terminal.set_context(workspace=self._workspace, model=label)
        self._terminal.write("my-agent", style="bold")
        self._terminal.write(
            "Press / for the menu · F2 for permissions · Alt+Enter or Ctrl+J for a new line",
            style="dim",
        )
        self._terminal.write(
            "Scroll or PgUp/PgDn for history · Ctrl+End for latest · Shift+drag to select text",
            style="dim",
        )
        self._observability.increment(TUI_SESSION_STARTED_METRIC)
        while not self._exit_requested:
            try:
                value = (await self._terminal.read("you> ")).strip()
            except EOFError:
                break
            except KeyboardInterrupt:
                self._terminal.write("按 /exit 退出；运行中 Ctrl+C 会取消当前 Run。")
                continue
            if value:
                await self.handle_input(value)
        self._observability.increment(TUI_SESSION_ENDED_METRIC)

    async def handle_input(self, value: str) -> None:
        if value.startswith("/"):
            await self._handle_command(value)
            return
        await self._start_message(value)

    async def _handle_command(self, raw: str) -> None:
        name, _, argument = raw.partition(" ")
        argument = argument.strip()
        if name in {"/exit", "/quit"}:
            if self._active_run_id is not None:
                await self._service.cancel(self._active_run_id)
            self._exit_requested = True
        elif name == "/help":
            self._terminal.write(
                "Commands",
                style="bold",
            )
            self._terminal.write(
                "  /new                         start a new conversation\n"
                "  /settings                    open settings in the input area\n"
                "  /resume [conversation-id]    list or restore conversations\n"
                "  /model [provider/name]       choose or change the model\n"
                "  /permissions                 manage session permissions\n"
                "  /permissions revoke <tool|all>  revoke session tool permissions\n"
                "  /compact                     compact older context\n"
                "  /retry                       retry the latest run\n"
                "  /recover [run-id]            recover an interrupted run\n"
                "  /undo                        hide the latest message\n"
                "  /cancel                      cancel the active run\n"
                "  /steer <correction>          redirect the active run\n"
                "  /exit                        leave my-agent",
                style="dim",
            )
        elif name == "/new":
            self._conversation_id = None
            self._latest_run_id = None
            self._terminal.set_conversation(None)
            self._show_permission_level(SessionPermissionLevel.DEFAULT)
            self._terminal.write("已开始新会话。")
        elif name == "/resume":
            await self._resume_conversation(argument)
        elif name == "/permissions":
            await self._manage_permissions(argument)
        elif name == "/model":
            await self._manage_models(argument)
        elif name == "/cancel":
            if self._active_run_id is None:
                self._terminal.write("当前没有运行中的 Run。")
            else:
                await self._service.cancel(self._active_run_id)
        elif name == "/steer":
            if self._active_run_id is None or not argument:
                self._terminal.write("用法: /steer <correction>（仅运行中可用）")
            else:
                await self._service.steer(self._active_run_id, argument)
                self._terminal.write("纠偏已持久化，将在下一个安全点生效。")
        elif name == "/retry":
            if self._latest_run_id is None:
                self._terminal.write("当前没有可重试的 Run。")
            else:
                if await self._use_recorded_model(self._latest_run_id):
                    await self._consume_stream(self._service.stream_retry(self._latest_run_id))
        elif name == "/recover":
            target = argument or (
                str(self._latest_run_id) if self._latest_run_id is not None else ""
            )
            try:
                run_id = UUID(target)
            except ValueError:
                self._terminal.write("用法: /recover <run-id>")
            else:
                if await self._use_recorded_model(run_id):
                    await self._consume_stream(self._service.stream_recover(run_id))
        elif name == "/undo":
            if self._conversation_id is None:
                self._terminal.write("当前没有会话。")
            else:
                await self._service.undo(self._conversation_id)
                self._terminal.write("最新可撤销消息已从后续上下文隐藏；原始事件仍保留。")
        elif name == "/compact":
            if self._conversation_id is None:
                self._terminal.write("当前没有可压缩的会话。")
            else:
                if self._latest_run_id is None or await self._use_recorded_model(
                    self._latest_run_id
                ):
                    await self._consume_stream(self._service.stream_compact(self._conversation_id))
                self._terminal.write("压缩检查完成; 只有完整原始消息段会生成一级摘要。")
        else:
            self._terminal.write(f"未知命令: {name}（使用 /help）")

    async def _manage_models(self, argument: str) -> None:
        current = f"{self._provider}/{self._model}" if self._provider else self._model
        if self._active_run_id is not None:
            self._terminal.write("请先完成或取消当前运行，再切换模型。", style="yellow")
            return
        if not argument:
            if not self._models:
                self._terminal.write(f"当前模型: {current}")
                self._terminal.write(
                    "models.json 尚未配置模型目录；可用 /model <name> 手动指定当前服务商的模型。"
                )
                return
            option = await self._terminal.choose_model(
                self._models,
                ModelOption(self._provider or "", self._model),
            )
            if option is None:
                return
        else:
            matches: list[ModelOption] = []
            option = next(
                (item for item in self._models if f"{item.provider}/{item.model}" == argument), None
            )
            if option is None:
                matches = [item for item in self._models if item.model == argument]
                option = next((item for item in matches if item.provider == self._provider), None)
                if option is None and len(matches) == 1:
                    option = matches[0]
            if option is None:
                has_current = any(item.provider == self._provider for item in self._models)
                if has_current or "/" in argument or len(matches) > 1:
                    self._terminal.write(
                        "未找到模型或名称不明确。输入 /model 在列表中选择。", style="yellow"
                    )
                    return
                option = ModelOption(self._provider or "", argument)

        if option == ModelOption(self._provider or "", self._model):
            return
        if self._select_model is not None and self._latest_run_id is not None:
            view = await self._service.get(self._latest_run_id)
            stopped = {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
            if view.state.status not in stopped:
                self._terminal.write("请先完成或取消待处理的运行，再切换模型。", style="yellow")
                return
        if await self._use_model(option):
            self._terminal.write(f"后续 Run 使用模型: {option.provider}/{option.model}")

    async def _use_model(self, option: ModelOption) -> bool:
        if self._select_model is None and option.provider != (self._provider or ""):
            self._terminal.write(
                "此入口不支持切换服务商；请使用 my-agent 终端入口。",
                style="yellow",
            )
            return False
        if self._select_model is not None:
            try:
                binding = await self._select_model(option)
            except Exception as error:
                self._terminal.write(
                    f"切换模型失败，保留原选择：{_terminal_error_text(str(error))}",
                    style="red",
                )
                return False
            self._service = binding.service
            self._observability = binding.observability
        self._provider = option.provider or None
        self._model = option.model
        label = f"{option.provider}/{option.model}" if option.provider else option.model
        self._terminal.set_context(workspace=self._workspace, model=label)
        self._terminal.set_model_names(f"{item.provider}/{item.model}" for item in self._models)
        return True

    async def _use_recorded_model(self, run_id: UUID) -> bool:
        if self._select_model is None:
            return True
        try:
            view = await self._service.get(run_id)
        except (KeyError, ValueError):
            self._terminal.write("未找到该运行。", style="yellow")
            return False
        started = next(
            (
                event
                for event in view.events
                if event.run_id == run_id and event.type == EventType.RUN_STARTED
            ),
            None,
        )
        if started is None:
            return True
        provider = started.payload.get("provider")
        if not isinstance(provider, str) or not provider:
            return True
        option = ModelOption(provider, view.state.model)
        if option == ModelOption(self._provider or "", self._model):
            return True
        if not await self._use_model(option):
            return False
        self._terminal.write(f"该运行沿用原模型: {provider}/{view.state.model}", style="dim")
        return True

    def _show_permission_level(self, level: SessionPermissionLevel) -> None:
        self._permission_level = level
        self._terminal.set_permission_level(level)

    async def _manage_permissions(self, argument: str) -> None:
        command, _, target = argument.partition(" ")
        target = target.strip()
        if argument and (command != "revoke" or not target):
            self._terminal.write("Press / and select /permissions to manage session permissions.")
            return
        conversation_id = self._conversation_id
        grants: list[ConversationToolGrant] = []
        if conversation_id is not None:
            conversation = (await self._service.get_conversation(conversation_id)).conversation
            grants = conversation.tool_grants
            permission = conversation.session_permission
            self._show_permission_level(
                permission.level if permission else SessionPermissionLevel.DEFAULT
            )
        if not argument:
            options = (
                ("default", "Default · Ask for each tool"),
                ("trusted", "Auto-approve R1 · Workspace writes"),
                ("full", "Auto-approve R1/R2 · Writes, commands, network and external actions"),
                *(
                    (f"revoke:{g.tool_name}", f"Revoke {g.tool_name} (v{g.tool_version})")
                    for g in grants
                ),
            )
            choice = await self._terminal.choose_permission(
                options,
                current=self._permission_level.value,
                title="Session permissions · Resets tool approvals · R3 needs two confirmations",
            )
            if choice is None:
                return
            if choice.startswith("revoke:"):
                target = choice.removeprefix("revoke:")
            else:
                await self._set_permission_level(SessionPermissionLevel(choice), bool(grants))
                return
        if target == "all":
            await self._set_permission_level(SessionPermissionLevel.DEFAULT, bool(grants))
            return
        selected = [g for g in grants if g.tool_name == target]
        if not selected or conversation_id is None:
            self._terminal.write("No active approval found for this tool.")
            return
        for grant in selected:
            try:
                await self._service.revoke_authorization(conversation_id, grant.grant_event_id)
            except ValueError:
                self._terminal.write("Finish or cancel the current run before revoking approval.")
                return
        self._terminal.write("Approval revoked. You'll be asked again next time.")

    async def _set_permission_level(
        self,
        level: SessionPermissionLevel,
        has_grants: bool,
    ) -> None:
        if self._conversation_id is not None and (level != self._permission_level or has_grants):
            try:
                await self._service.set_session_permission(self._conversation_id, level)
            except ValueError:
                self._terminal.write("Finish or cancel the run before changing permissions.")
                return
        self._show_permission_level(level)
        self._terminal.write(
            f"Session permissions · {_LEVEL_NAMES[level]}. R3 still requires two confirmations."
        )

    async def _resume_conversation(self, raw_id: str) -> None:
        if not raw_id:
            summaries = await self._service.list_conversations()
            rows = [
                (
                    str(item.conversation_id),
                    item.status,
                    item.model,
                    _conversation_label(item),
                )
                for item in summaries
            ]
            if rows:
                chosen = await self._terminal.choose_conversation(rows, self._conversation_id)
                if chosen is None:
                    return
                raw_id = str(chosen)
            else:
                self._terminal.write("No conversations to resume.")
                return
        try:
            conversation_id = UUID(raw_id)
            view = await self._service.get_conversation(conversation_id)
        except (KeyError, ValueError):
            self._terminal.write("未找到该会话或 ID 无效。")
            return
        latest = view.conversation.latest_run
        if latest.workspace_key != workspace_binding_key(self._workspace):
            recorded = latest.workspace_root or "另一个工作区"
            self._terminal.write(f"拒绝恢复：该会话属于 {recorded}。请在那个目录启动后再继续。")
            return
        if latest.workspace_path not in {"", "."}:
            self._terminal.write("拒绝恢复：会话绑定的工作区与当前 TUI 根目录不匹配。")
            return
        if not await self._use_recorded_model(latest.run_id):
            return
        self._conversation_id = conversation_id
        self._latest_run_id = latest.run_id
        self._model = latest.model or self._model
        label = f"{self._provider}/{self._model}" if self._provider else self._model
        self._terminal.set_context(workspace=self._workspace, model=label)
        self._terminal.set_conversation(None)
        self._terminal.set_conversation(conversation_id)
        permission = view.conversation.session_permission
        self._show_permission_level(
            permission.level if permission else SessionPermissionLevel.DEFAULT
        )
        self._terminal.write(
            f"已恢复 {conversation_id}（{len(view.conversation.messages)} 条可见消息）。"
        )
        self._terminal.write("─ Conversation history ─", style="dim")
        reasoning_by_run: dict[UUID, list[str]] = {}
        for event in view.events:
            if event.type != EventType.MODEL_COMPLETED:
                continue
            reasoning = event.payload.get("reasoning")
            if isinstance(reasoning, str) and reasoning:
                reasoning_by_run.setdefault(event.run_id, []).append(reasoning)
        for message in view.conversation.messages:
            if message.role == "user":
                self._terminal.show_user_message(message.content)
            else:
                for reasoning in reasoning_by_run.get(message.run_id, []):
                    self._write_reasoning(reasoning)
                    self._close_reasoning_block()
                self._terminal.finish_answer(message.content)
                self._terminal.write()
        for event in view.events:
            if event.type == EventType.MODEL_COMPLETED:
                self._add_event_usage(event)
        if latest.status == RunStatus.FAILED:
            self._latest_model_failure = None
            for event in view.events:
                if event.run_id != latest.run_id:
                    continue
                if event.type in {EventType.MODEL_STARTED, EventType.MODEL_COMPLETED}:
                    self._latest_model_failure = None
                elif event.type == EventType.MODEL_FAILED:
                    self._latest_model_failure = event
                elif event.type == EventType.RUN_FAILED:
                    self._render_event(event)
        if latest.status == RunStatus.PAUSED:
            pending = (await self._service.get(latest.run_id)).state.pending_action_preview
            if pending is not None:
                self._terminal.write(pending.summary)
                if pending.diff:
                    self._terminal.show_diff(pending.diff)
            await self._after_stream()
        elif latest.status == RunStatus.RUNNING:
            self._terminal.write("检测到中断的运行, 正在从 AgentEvent 恢复。")
            await self._consume_stream(self._service.stream_recover(latest.run_id))

    async def _start_message(self, value: str) -> None:
        self._terminal.show_user_message(value)
        if self._conversation_id is None:
            stream = self._service.stream_start(
                value,
                model=self._model,
                instructions=self._instructions,
                workspace=self._workspace,
                permission_level=self._permission_level,
            )
        else:
            stream = self._service.stream_follow_up(
                self._conversation_id,
                value,
                model=self._model,
                instructions=self._instructions,
            )
        await self._consume_stream(stream)

    async def _consume_stream(self, stream: AsyncIterator[AgentEvent]) -> None:
        self._saw_reasoning = False
        self._reasoning_open = False
        self._reasoning_pending = ""
        self._latest_model_failure = None
        with self._observability.start_span(TUI_TURN_SPAN) as span:
            try:
                await self._consume_with_live_controls(stream)
            except Exception as error:
                span.set_error(type(error).__name__)
                self._close_reasoning_block()
                self._terminal.finish_answer()
                self._terminal.write(
                    f"运行失败: {type(error).__name__}: {_terminal_error_text(str(error))}",
                    style="red",
                )
                self._observability.increment(
                    TUI_TURN_FAILED_METRIC,
                    attributes={ERROR_TYPE: type(error).__name__},
                )
            finally:
                self._close_reasoning_block()
                self._terminal.finish_answer()
                self._active_run_id = None

    async def _consume_with_live_controls(self, stream: AsyncIterator[AgentEvent]) -> None:
        queue: asyncio.Queue[AgentEvent | Exception | None] = asyncio.Queue()

        async def produce() -> None:
            try:
                async for event in stream:
                    queue.put_nowait(event)
            except Exception as error:
                # Async generator failures happen in the producer Task. Forward them to the
                # consumer so it cannot wait forever on an empty event queue.
                queue.put_nowait(error)
            finally:
                queue.put_nowait(None)

        producer = asyncio.create_task(produce())
        next_event = asyncio.create_task(queue.get())
        control = asyncio.create_task(self._terminal.read("[running] > "))
        cancel_run_id: UUID | None = None
        try:
            while True:
                waiting = {next_event, control} if cancel_run_id is None else {next_event}
                done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                if next_event in done:
                    event = next_event.result()
                    if event is None:
                        break
                    if isinstance(event, Exception):
                        raise event
                    self._active_run_id = event.run_id
                    self._render_event(event)
                    next_event = asyncio.create_task(queue.get())
                if control in done:
                    try:
                        value = control.result().strip()
                    except KeyboardInterrupt:
                        value = "/cancel"
                    if value == "/cancel" and self._active_run_id is not None:
                        cancel_run_id = self._active_run_id
                        # The stream owns tool execution and records its interruption
                        # before closing. Persist run.cancelled only after that cleanup.
                        producer.cancel()
                        continue
                    if value:
                        try:
                            await self._handle_live_control(value)
                        except (KeyError, ValueError) as error:
                            self._terminal.write(
                                f"操作失败: {_terminal_error_text(str(error))}", style="red"
                            )
                    control = asyncio.create_task(self._terminal.read("[running] > "))
        finally:
            for task in (producer, next_event, control):
                if not task.done():
                    task.cancel()
            await asyncio.gather(producer, next_event, control, return_exceptions=True)
        if cancel_run_id is not None:
            view = await self._service.get(cancel_run_id)
            if view.state.status not in {RunStatus.COMPLETED, RunStatus.FAILED}:
                view = await self._service.cancel(cancel_run_id)
                self._render_event(view.events[-1])
            return
        await self._after_stream()

    async def _handle_live_control(self, value: str) -> None:
        if self._active_run_id is None:
            self._terminal.write("Run 尚未建立，请稍后重试。")
            return
        self._close_reasoning_block()
        self._terminal.write(f"↳ {value}", style="user")
        if value.startswith("/steer "):
            await self._service.steer(self._active_run_id, value.removeprefix("/steer ").strip())
            self._terminal.write("纠偏已持久化。")
        elif value.startswith("/"):
            self._terminal.write("运行中仅支持 /cancel 和 /steer <correction>。")
        else:
            await self._service.steer(self._active_run_id, value)
            self._terminal.write("输入已作为纠偏持久化。")

    def _write_reasoning(self, delta: str) -> None:
        parts: list[str] = []
        for part in re.split(r"(\s+)", _answer_display_text(delta)):
            if not part:
                continue
            if part.isspace():
                if self._reasoning_open:
                    if "\n" in part or "\n" in self._reasoning_pending:
                        self._reasoning_pending = "\n"
                    else:
                        self._reasoning_pending += part
                continue
            if not self._reasoning_open:
                self._reasoning_open = True
            elif self._reasoning_pending:
                parts.append(self._reasoning_pending)
            parts.append(part)
            self._reasoning_pending = ""
        if parts:
            self._terminal.write("".join(parts), end="", style="reasoning")

    def _close_reasoning_block(self) -> None:
        self._reasoning_pending = ""
        if self._reasoning_open:
            self._terminal.write("\n")
            self._reasoning_open = False

    def _render_event(self, event: AgentEvent) -> None:
        if event.type == EventType.RUN_STARTED:
            self._latest_model_failure = None
            self._active_run_id = event.run_id
            self._latest_run_id = event.run_id
            self._conversation_id = event.resolved_conversation_id
            self._terminal.set_conversation(self._conversation_id)
        elif event.type == EventType.MODEL_STARTED:
            self._latest_model_failure = None
            if not event.payload.get("output_continuation"):
                self._terminal.finish_answer()
            self._saw_reasoning = False
            self._close_reasoning_block()
        elif event.type == EventType.MESSAGE_DELTA:
            delta = str(event.payload.get("delta", ""))
            if event.payload.get("kind") == "reasoning":
                self._saw_reasoning = True
                self._write_reasoning(delta)
            else:
                self._close_reasoning_block()
                self._terminal.stream_answer(delta)
        elif event.type == EventType.MESSAGE_COMPLETED:
            self._close_reasoning_block()
            self._terminal.finish_answer(str(event.payload.get("content", "")))
        elif event.type == EventType.MODEL_COMPLETED:
            self._latest_model_failure = None
            if event.payload.get("stop_reason") == "output_limit":
                self._close_reasoning_block()
                if event.payload.get("warning"):
                    self._terminal.write("⚠ 单次输出达到上限，正在自动继续。", style="yellow")
            has_tool_calls = bool(event.payload.get("tool_calls"))
            showed_preamble = has_tool_calls and self._terminal.finish_answer()
            reasoning = event.payload.get("reasoning")
            if isinstance(reasoning, str) and reasoning and not self._saw_reasoning:
                self._write_reasoning(reasoning)
                self._saw_reasoning = True
            if has_tool_calls and not showed_preamble:
                preamble = event.payload.get("final_text")
                if isinstance(preamble, str) and preamble.strip():
                    self._close_reasoning_block()
                    self._terminal.write(preamble.strip())
            self._add_event_usage(event)
        elif event.type == EventType.MODEL_FAILED:
            # Intermediate attempts can recover; show their details only on final failure.
            self._latest_model_failure = event
        elif event.type in {
            EventType.TOOL_PROPOSED,
            EventType.TOOL_STARTED,
            EventType.TOOL_COMPLETED,
            EventType.TOOL_FAILED,
        }:
            self._close_reasoning_block()
            call = cast(dict[str, Any], event.payload.get("call", {}))
            name = str(call.get("name", "tool"))
            key = f"{event.run_id}:{call.get('call_id', event.id)}"
            label, style = f"◇ {name}", "yellow"
            if event.type == EventType.TOOL_COMPLETED:
                label, style = f"✓ {name}", "green"
            elif event.type == EventType.TOOL_FAILED:
                label, style = f"✗ {_tool_failure_message(event)}", "red"
            self._terminal.update_tool(key, label, style=style)
        elif event.type == EventType.TOOL_APPROVAL_REQUIRED:
            preview = cast(dict[str, Any] | None, event.payload.get("preview"))
            if isinstance(preview, dict):
                self._terminal.write(str(preview.get("summary", "Approval required")))
                diff = preview.get("diff")
                if isinstance(diff, str) and diff:
                    self._terminal.show_diff(diff)
        elif event.type == EventType.SESSION_PERMISSION_SET:
            self._show_permission_level(SessionPermissionLevel(event.payload["level"]))
            self._terminal.write(f"Session permissions · {_LEVEL_NAMES[self._permission_level]}")
        elif event.type == EventType.AUTHORIZATION_GRANTED:
            tool_name = str(event.payload.get("tool_name", "tool"))
            self._terminal.write(
                f"Allowed {tool_name} for this session. Select /permissions to revoke access."
            )
        elif event.type in {EventType.CONTEXT_COMPACTED, EventType.CONVERSATION_CONTEXT_COMPACTED}:
            self._terminal.write("◇ Context compacted from original messages", style="dim")
        elif event.type == EventType.RUN_FAILED:
            self._close_reasoning_block()
            self._terminal.finish_answer()
            self._terminal.write(
                _run_failure_message(event, self._model, self._latest_model_failure),
                style="red",
            )
        elif event.type == EventType.RUN_CANCELLED:
            self._close_reasoning_block()
            self._terminal.finish_answer()
            self._terminal.write("已取消", style="yellow")
        elif event.type == EventType.RUN_PAUSED:
            self._terminal.write("◆ Approval required", style="yellow")

    def _add_event_usage(self, event: AgentEvent) -> None:
        raw_usage = event.payload.get("usage")
        if not isinstance(raw_usage, dict):
            return
        usage = cast(dict[str, Any], raw_usage)
        self._terminal.add_usage(
            input_tokens=_non_negative_int(usage.get("input_tokens")),
            output_tokens=_non_negative_int(usage.get("output_tokens")),
        )

    async def _after_stream(self) -> None:
        if self._latest_run_id is None:
            return
        view = await self._service.get(self._latest_run_id)
        if view.state.status != RunStatus.PAUSED:
            return
        preview = view.state.pending_action_preview
        if preview is None:
            self._terminal.write("Run paused. No verifiable action preview available.", style="red")
            return
        decision, scope = await self._read_approval_choice(
            preview, confirmation=view.state.pending_approval_stage == "confirmation"
        )
        await self._consume_stream(
            self._service.stream_resume(
                view.state.run_id,
                decision,
                action_digest=preview.action_digest,
                scope=scope,
            )
        )

    async def _read_approval_choice(
        self,
        preview: ActionPreview,
        *,
        confirmation: bool = False,
    ) -> tuple[ApprovalDecision, ApprovalScope]:
        options = [("once", "Confirm this action" if confirmation else "Allow once")]
        if not confirmation and preview.details.get("risk_level") in {
            risk.value for risk in RiskLevel if risk.supports_conversation_authorization
        }:
            tool_name = str(preview.details.get("tool", "this tool"))
            options.extend(
                [
                    (
                        "conversation",
                        f"Allow {tool_name} this session, even with different arguments",
                    ),
                    (
                        "conversation_all",
                        "Allow all R1/R2 tools this session, including commands and network access",
                    ),
                ]
            )
        options.append(("deny", "Deny"))
        choice = await self._terminal.choose_permission(
            tuple(options),
            title=(
                "R3 · Final confirmation"
                if confirmation
                else "Tool approval · R3 requires two confirmations"
            ),
        )
        if choice is None or choice == "deny" or choice not in dict(options):
            return ApprovalDecision.DENY, ApprovalScope.ONCE
        return ApprovalDecision.APPROVE, ApprovalScope(choice)


def _answer_display_text(text: str) -> str:
    # Some terminal fonts draw the single Celsius glyph across two cells while
    # Unicode width tables count one. Use the equivalent, consistently sized pair.
    text = text.replace("℃", "°C")
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text.replace("\r\n", "\n"))


def _open_markdown_link(url: str, event: MouseEvent) -> NotImplementedType | None:
    if event.event_type != MouseEventType.MOUSE_UP or event.button != MouseButton.LEFT:
        return NotImplemented
    import webbrowser

    webbrowser.open(url)
    return None


def _markdown_fragments(content: str, width: int) -> StyleAndTextTuples:
    # Keep Rich off the TUI startup path.
    from rich.console import Console, ConsoleOptions, RenderResult
    from rich.markdown import Markdown, MarkdownElement, TableElement
    from rich.segment import Segment
    from rich.table import Table
    from rich.theme import Theme

    class WrappingTableElement(TableElement):
        def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
            for table in super().__rich_console__(console, options):
                if isinstance(table, Table):
                    for column in table.columns:
                        column.overflow = "fold"
                yield table

    class WrappingMarkdown(Markdown):
        elements: ClassVar[dict[str, type[MarkdownElement]]] = {
            **Markdown.elements,
            "table_open": WrappingTableElement,
        }

    theme = Theme(
        {
            **{f"markdown.h{level}": "bold" for level in range(1, 7)},
            "markdown.link_url": "bright_blue underline",
        }
    )
    console = Console(width=width, legacy_windows=False, theme=theme)
    markdown = WrappingMarkdown(_answer_display_text(content), hyperlinks=True)
    fragments: StyleAndTextTuples = []
    segments = (segment for segment in console.render(markdown) if not segment.is_control)
    for line in Segment.split_lines(segments):
        # Rich pads prose to the console width. Keep padding only for styled backgrounds.
        while line and not (line[-1].style and line[-1].style.bgcolor):
            segment = line.pop()
            if text := segment.text.rstrip():
                line.append(Segment(text, segment.style))
                break
        for text, style, _ in line:
            attributes: list[str] = []
            if style:
                attributes.extend(
                    name
                    for name in ("bold", "italic", "underline", "strike")
                    if getattr(style, name)
                )
                if style.color:
                    attributes.append(style.color.get_truecolor().hex)
                if style.bgcolor:
                    attributes.append(f"bg:{style.bgcolor.get_truecolor().hex}")
            style_text = " ".join(attributes)
            url = style.link if style else None
            if url:
                try:
                    parsed = urlsplit(url)
                except ValueError:
                    pass
                else:
                    if parsed.scheme in {"http", "https"} and parsed.netloc:
                        fragments.append((style_text, text, partial(_open_markdown_link, url)))
                        continue
            fragments.append((style_text, text))
        fragments.append(("", "\n"))
    return fragments


def _slice_fragment(fragment: OneStyleAndTextTuple, span: slice) -> OneStyleAndTextTuple:
    style, text = fragment[:2]
    if len(fragment) == 3:
        return style, text[span], fragment[2]
    return style, text[span]


def _scrollback_formatted_text(fragments: StyleAndTextTuples) -> StyleAndTextTuples:
    """Keep the live-window gutter when committing completed lines to terminal scrollback."""

    result: StyleAndTextTuples = []
    at_line_start = True
    for style, text, *_ in fragments:
        start = 0
        while start < len(text):
            newline_at = text.find("\n", start)
            if newline_at == -1:
                chunk = text[start:]
                newline = False
                start = len(text)
            else:
                chunk = text[start:newline_at]
                newline = True
                start = newline_at + 1
            if at_line_start:
                result.append(("class:output.gutter", "  "))
            if chunk:
                result.append((style or "class:output", chunk))
            if newline:
                result.append(("", "\n"))
                at_line_start = True
            else:
                at_line_start = False
    return result


def _format_tokens(count: int) -> str:
    if count < 1_000:
        return str(count)
    if count < 10_000:
        return f"{count / 1_000:.1f}k"
    if count < 1_000_000:
        return f"{round(count / 1_000)}k"
    if count < 10_000_000:
        return f"{count / 1_000_000:.1f}M"
    return f"{round(count / 1_000_000)}M"


def _truncate_display(value: str, width: int) -> str:
    if width <= 0:
        return ""
    if get_cwidth(value) <= width:
        return value
    suffix = "…"
    target = max(0, width - get_cwidth(suffix))
    result: list[str] = []
    used = 0
    for character in value:
        character_width = max(0, get_cwidth(character))
        if used + character_width > target:
            break
        result.append(character)
        used += character_width
    return "".join(result) + suffix


def _wrap_display_lines(value: str, width: int) -> list[str]:
    width = max(1, width)
    wrapped: list[str] = []
    for source_line in value.split("\n"):
        current: list[str] = []
        used = 0
        for character in source_line:
            character_width = max(0, get_cwidth(character))
            if current and used + character_width > width:
                wrapped.append("".join(current))
                current = []
                used = 0
            current.append(character)
            used += character_width
        wrapped.append("".join(current))
    return wrapped or [""]


def _non_negative_int(value: object) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


async def run_terminal_agent(
    service: AgentService,
    observability: Observability,
    *,
    workspace: Path,
    state_dir: Path,
    model: str,
    instructions: str,
    provider: str | None = None,
    models: tuple[ModelOption, ...] = (),
    select_model: Callable[[ModelOption], Awaitable[ModelBinding]] | None = None,
) -> None:
    """生产终端入口；输入和增量输出共享一个 Prompt Toolkit 渲染循环。"""

    terminal = PromptToolkitTerminal(
        state_dir,
        model_names=(f"{option.provider}/{option.model}" for option in models),
    )
    await terminal.start()
    try:
        await TerminalAgent(
            service,
            terminal,
            observability,
            workspace=workspace,
            model=model,
            instructions=instructions,
            provider=provider,
            models=models,
            select_model=select_model,
        ).run()
    finally:
        await terminal.stop()


_MODEL_FAILURE_GUIDANCE = {
    "account_quota": (
        "模型服务余额或账户额度不足。",
        "请检查服务商账户余额和额度；补充后使用 /retry，或用 /model 切换可用模型。",
    ),
    "authentication": (
        "模型服务认证失败或没有访问权限。",
        "请检查服务商 API 密钥和模型访问权限；更新配置后重新启动。",
    ),
    "rate_limit": ("模型服务请求限流。", "请稍后使用 /retry，或用 /model 切换可用模型。"),
    "timeout": ("模型请求超时。", "请检查网络连接和服务状态，稍后使用 /retry。"),
    "transient": ("模型服务暂时不可用或连接中断。", "请检查网络和服务状态，稍后使用 /retry。"),
    "context_window": ("输入超过模型上下文限制。", "请缩短输入，或使用 /compact 后重新发送。"),
    "invalid_request": (
        "模型服务拒绝了请求。",
        "请根据服务返回的信息检查模型名称、接口地址和请求参数。",
    ),
    "incomplete_stream": ("模型响应流提前结束。", "请检查网络和服务状态，稍后使用 /retry。"),
}


def _terminal_error_text(value: str) -> str:
    """Keep useful diagnostics bounded, without credentials or terminal escape commands."""

    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", value)
    value = re.sub(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", "[REDACTED]", value)
    value = re.sub(
        r"""(?ix)(["']?(?:api[ _-]?key(?:\s+provided)?|authorization|cookie|password|
        (?:access|refresh|session)[_-]?token|client[_-]?secret)["']?\s*[:=]\s*)
        (?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;}]+)""",
        r"\1[REDACTED]",
        value,
    )
    value = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[REDACTED]", value)
    value = " ".join("".join(c for c in value if c.isprintable() or c.isspace()).split())
    return value if len(value) <= 2000 else value[:2000] + "…（错误信息已截断）"


def _run_failure_message(
    event: AgentEvent,
    model: str,
    model_failure: AgentEvent | None,
) -> str:
    """Render final failure facts, including legacy SDK error strings already in events."""

    payload = event.payload
    if (
        model_failure is not None
        and model_failure.run_id == event.run_id
        and model_failure.payload.get("error") == payload.get("error")
    ):
        payload = {**model_failure.payload, **payload}
    raw_error = payload.get("error")
    details = _terminal_error_text(str(raw_error)) if raw_error else "事件未记录具体错误原因。"
    status = payload.get("status_code")
    if not isinstance(status, int):
        match = re.search(
            r"(?i)(?:HTTP\s+|Error code:\s*|status_code\s*[:=]\s*)([45]\d{2})\b", details
        )
        status = int(match[1]) if match else None
    category = str(payload.get("category", ""))
    if category not in _MODEL_FAILURE_GUIDANCE:
        category = {
            401: "authentication",
            402: "account_quota",
            403: "authentication",
            408: "timeout",
            429: "rate_limit",
            400: "invalid_request",
            404: "invalid_request",
            422: "invalid_request",
        }.get(status or 0, "transient" if isinstance(status, int) and status >= 500 else "")
    reason, guidance = _MODEL_FAILURE_GUIDANCE.get(
        category,
        ("运行未能完成。", "请根据错误信息排查；修复后可使用 /retry。"),
    )
    http = f" · HTTP {status}" if status is not None else ""
    return (
        f"✗ Run failed{http} · 模型 {_terminal_error_text(model)}\n"
        f"  原因：{reason}\n"
        f"  错误详情：{details}\n"
        f"  建议：{guidance}\n"
        f"  Run: {event.run_id}"
    )


def _tool_failure_message(event: AgentEvent) -> str:
    """Render structured, bounded error metadata without exposing raw tool output."""

    raw_call = event.payload.get("call")
    call = cast(dict[str, Any], raw_call) if isinstance(raw_call, dict) else {}
    tool_name = str(call.get("name", "tool"))[:80]
    error_type = event.payload.get("error_type")
    error_code = event.payload.get("error_code")
    public_summary = event.payload.get("error_summary")
    if isinstance(public_summary, str) and public_summary:
        summary = public_summary[:300]
    elif error_code == "invalid_arguments":
        summary = "Tool arguments did not match the declared contract."
    elif isinstance(error_code, str) and error_code:
        summary = f"Failure code: {error_code[:80]}."
    else:
        summary = "Tool execution failed; use timeline for the correlated details."
    suffix = f" [{str(error_type)[:80]}]" if isinstance(error_type, str) else ""
    return f"{tool_name} failed: {summary}{suffix}"
