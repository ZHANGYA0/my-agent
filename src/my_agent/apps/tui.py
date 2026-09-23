"""本地交互式终端 adapter。

TUI 只消费 :class:`AgentService` 的应用端口与 AgentEvent；它不直接调用 Provider、
Tool、数据库或 Runtime 实现，也不保存可影响恢复语义的第二份状态。
"""

# ruff: noqa: RUF001, RUF002

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any, ClassVar, NamedTuple, Protocol, cast
from uuid import UUID

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.data_structures import Point
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Dimension, Float, FloatContainer, HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.menus import CompletionsMenu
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
    RiskLevel,
    RunStatus,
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

    place = item.workspace_root or "未记录目录"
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

    def show_user_message(self, value: str) -> None: ...

    def show_diff(self, diff: str) -> None: ...

    def show_conversations(self, rows: list[tuple[str, str, str, str]]) -> None: ...


class _SlashCommand(NamedTuple):
    name: str
    description: str


_SLASH_COMMANDS = (
    _SlashCommand("/new", "Start a new conversation"),
    _SlashCommand("/resume", "List or restore conversations"),
    _SlashCommand("/model", "Show or change the model"),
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

    def get_completions(self, document: Document, complete_event: object) -> Iterable[Completion]:
        del complete_event
        text = document.text_before_cursor
        if not text.startswith("/") or " " in text or "\n" in text:
            return
        query = text.casefold()
        for command in _SLASH_COMMANDS:
            if query in command.name.casefold():
                yield Completion(
                    command.name,
                    start_position=-len(text),
                    display=command.name,
                    display_meta=command.description,
                )


class PromptToolkitTerminal:
    """由单个 Prompt Toolkit 应用协调输入和增量输出的终端实现。"""

    _MAX_OUTPUT_CHARS = 250_000
    _STYLE_ALIASES: ClassVar[dict[str, str]] = {
        "bold cyan": "class:accent.bold",
        "dim": "class:muted",
        "yellow": "class:warning",
        "green": "class:success",
        "red": "class:error",
        "assistant": "class:assistant",
        "reasoning": "class:reasoning",
    }

    def __init__(self, state_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        self._inputs: asyncio.Queue[str] = asyncio.Queue()
        self._prompt = "❯ "
        self._workspace = ""
        self._model = ""
        self._status = "● Ready"
        self._conversation_id: UUID | None = None
        self._input_tokens = 0
        self._output_tokens = 0
        self._output_text = ""
        self._output_fragments: list[tuple[str, str]] = []
        self._output_cursor_line = 0
        self._pending_scrollback: list[tuple[str, str]] = []
        self._has_scrollback = False
        self._scrollback_flush_scheduled = False
        self._scrollback_flush_task: asyncio.Task[None] | None = None
        self._output_control = FormattedTextControl(
            self._output_formatted_text,
            focusable=False,
            show_cursor=False,
            get_cursor_position=self._output_cursor_position,
        )
        self._output = Window(
            content=self._output_control,
            wrap_lines=True,
            height=Dimension(min=1),
            dont_extend_height=True,
            style="class:output",
            get_line_prefix=lambda _line, _wrap: [("class:output.gutter", "  ")],
        )
        self._input = TextArea(
            text="",
            multiline=True,
            prompt=lambda: self._prompt,
            history=FileHistory(str(state_dir / "history")),
            completer=_SlashCommandCompleter(),
            complete_while_typing=True,
            accept_handler=self._accept_input,
            style="class:input",
            height=Dimension(min=1, preferred=1, max=6),
            wrap_lines=True,
            dont_extend_height=True,
        )
        self._footer = FormattedTextControl(self._footer_text)
        bindings = KeyBindings()

        @bindings.add("c-c")
        def _cancel_or_clear_input(_event: object) -> None:
            self._input.buffer.reset()
            value = "/cancel" if self._status == "● Working" else ""
            if value:
                self._inputs.put_nowait(value)

        @bindings.add("c-d")
        def _exit(_event: object) -> None:
            self._inputs.put_nowait("/exit")

        @bindings.add("enter", eager=True)
        def _submit(event: Any) -> None:
            if event.app.layout.has_focus(self._input):
                buffer = self._input.buffer
                completion_state = buffer.complete_state
                if completion_state is not None and buffer.text not in {
                    command.name for command in _SLASH_COMMANDS
                }:
                    completion = completion_state.current_completion
                    if completion is not None:
                        buffer.apply_completion(completion)
                        return
                buffer.validate_and_handle()

        @bindings.add("escape", "enter", eager=True)
        @bindings.add("c-j", eager=True)
        def _newline(event: Any) -> None:
            if event.app.layout.has_focus(self._input):
                event.current_buffer.insert_text("\n")

        @bindings.add("up", eager=True)
        def _history_or_up(event: Any) -> None:
            buffer = event.current_buffer
            if buffer.complete_state is not None:
                buffer.complete_previous()
            elif buffer.document.cursor_position_row == 0:
                buffer.history_backward()
            else:
                buffer.cursor_up()

        @bindings.add("down", eager=True)
        def _history_or_down(event: Any) -> None:
            buffer = event.current_buffer
            if buffer.complete_state is not None:
                buffer.complete_next()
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
                "user.message": "bg:#363646 #f2f2f3",
                "accent.bold": "#7dcfff bold",
                "muted": "#565f89",
                "warning": "#e0af68",
                "success": "#9ece6a",
                "error": "#f7768e",
                "assistant": "#7dcfff bold",
                "reasoning": "#737aa2",
                "separator": "#3b4261",
                "completion-menu.completion": "bg:#24283b #a9b1d6",
                "completion-menu.completion.current": "bg:#414868 #ffffff bold",
                "completion-menu.meta.completion": "bg:#24283b #565f89",
                "completion-menu.meta.completion.current": "bg:#414868 #c0caf5",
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
                self._output,
                Window(height=1, char="─", style="class:input.border"),
                self._input,
                Window(height=1, char="─", style="class:input.border"),
                Window(content=self._footer, height=2, style="class:footer"),
            ]
        )
        application: Application[None] = Application(
            layout=Layout(
                FloatContainer(
                    content=body,
                    floats=[
                        Float(
                            xcursor=True,
                            ycursor=True,
                            content=CompletionsMenu(
                                max_height=11,
                                scroll_offset=1,
                                display_arrows=True,
                            ),
                        )
                    ],
                ),
                focused_element=self._input,
            ),
            key_bindings=self._bindings,
            style=self._style,
            full_screen=False,
            mouse_support=False,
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
        """结束渲染循环并保留最后一屏输出。"""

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
        approving = prompt.startswith("approve ")
        self._prompt = "↳ " if running else ("◆ " if approving else "❯ ")
        self._status = "● Working" if running else ("◆ Approval" if approving else "● Ready")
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

    def show_user_message(self, value: str) -> None:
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

    def show_conversations(self, rows: list[tuple[str, str, str, str]]) -> None:
        self._append_output("Local conversations\n", "class:accent.bold")
        lines = ["Conversation                           Status      Model"]
        for row in rows:
            conversation, status, model, preview = row
            lines.append(f"{conversation:<36} {status[:10]:<11} {model[:16]}")
            if preview:
                lines.append(f"  {preview[:160]}")
        self._append_output("\n".join(lines) + "\n", "class:muted")

    def _accept_input(self, buffer: Buffer) -> bool:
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
        status_style = "class:footer.running" if running or approving else "class:footer.status"
        usage = f"↑{_format_tokens(self._input_tokens)} ↓{_format_tokens(self._output_tokens)}"
        if running:
            status = "● Working · /cancel /steer"
        elif approving:
            status = "◆ Approval · o once / s session / d deny"
        else:
            status = self._status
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
        return Point(x=0, y=self._output_cursor_line)

    def _output_formatted_text(self) -> StyleAndTextTuples:
        return cast(StyleAndTextTuples, self._output_fragments)

    def _output_line_count(self) -> int:
        return max(1, self._output_text.count("\n") + 1)

    def _append_output(self, value: str, style: str = "") -> None:
        self._output_text += value
        self._output_fragments.append((style, value))
        self._commit_completed_live_output()
        if len(self._output_text) > self._MAX_OUTPUT_CHARS:
            excess = len(self._output_text) - self._MAX_OUTPUT_CHARS
            self._output_text = self._output_text[excess:]
            while excess > 0 and self._output_fragments:
                fragment_style, text = self._output_fragments[0]
                if len(text) <= excess:
                    excess -= len(text)
                    self._output_fragments.pop(0)
                else:
                    self._output_fragments[0] = (fragment_style, text[excess:])
                    excess = 0
        self._output_cursor_line = self._output_line_count() - 1
        if self._application is not None:
            self._application.invalidate()

    def _application_is_running(self) -> bool:
        application = self._application
        return application is not None and application.is_running

    def _commit_completed_live_output(self) -> None:
        if not self._application_is_running():
            return
        completed = self._take_completed_output()
        if not completed:
            return
        self._pending_scrollback.extend(completed)
        self._schedule_scrollback_flush()

    def _take_completed_output(self) -> list[tuple[str, str]]:
        last_newline = self._output_text.rfind("\n")
        if last_newline < 0:
            return []
        completed_len = last_newline + 1
        completed: list[tuple[str, str]] = []
        remaining: list[tuple[str, str]] = []
        consumed = 0
        for style, text in self._output_fragments:
            if consumed >= completed_len:
                remaining.append((style, text))
                continue
            take = completed_len - consumed
            if len(text) <= take:
                completed.append((style, text))
                consumed += len(text)
            else:
                completed.append((style, text[:take]))
                remaining.append((style, text[take:]))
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

    async def _print_scrollback(self, fragments: list[tuple[str, str]]) -> None:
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

    def _restore_live_output(self, fragments: list[tuple[str, str]]) -> None:
        self._output_fragments = fragments + self._output_fragments
        self._output_text = "".join(text for _, text in self._output_fragments)
        self._output_cursor_line = self._output_line_count() - 1
        if self._application is not None:
            self._application.invalidate()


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
    ) -> None:
        self._service = service
        self._terminal = terminal
        self._observability = observability
        self._workspace = workspace.resolve()
        self._model = model
        self._instructions = instructions
        self._conversation_id: UUID | None = None
        self._latest_run_id: UUID | None = None
        self._active_run_id: UUID | None = None
        self._saw_delta = False
        self._saw_reasoning = False
        self._reasoning_open = False
        self._exit_requested = False

    async def run(self) -> None:
        """运行单个本地 TUI session；关闭后全部可恢复状态仍来自事件库。"""

        self._terminal.set_context(workspace=self._workspace, model=self._model)
        self._terminal.write("my-agent", style="bold cyan")
        self._terminal.write(
            "Type / for commands. Alt+Enter or Ctrl+J adds a new line.", style="dim"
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
                style="bold cyan",
            )
            self._terminal.write(
                "  /new                         start a new conversation\n"
                "  /resume [conversation-id]    list or restore conversations\n"
                "  /model [name]                show or change the model\n"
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
            self._terminal.write("已开始新会话。")
        elif name == "/resume":
            await self._resume_conversation(argument)
        elif name == "/model":
            if argument:
                self._model = argument
                self._terminal.set_context(workspace=self._workspace, model=self._model)
                self._terminal.write(f"后续 Run 使用模型: {self._model}")
            else:
                self._terminal.write(f"当前模型: {self._model}")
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
                await self._consume_stream(self._service.stream_compact(self._conversation_id))
                self._terminal.write("压缩检查完成; 只有完整原始消息段会生成一级摘要。")
        else:
            self._terminal.write(f"未知命令: {name}（使用 /help）")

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
                self._terminal.show_conversations(rows)
            else:
                self._terminal.write("还没有历史会话。")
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
        self._conversation_id = conversation_id
        self._latest_run_id = latest.run_id
        self._model = latest.model or self._model
        self._terminal.set_context(workspace=self._workspace, model=self._model)
        self._terminal.set_conversation(None)
        self._terminal.set_conversation(conversation_id)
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
                    self._terminal.write("Reasoning", style="dim")
                    self._terminal.write(reasoning, style="reasoning")
                    self._terminal.write()
                self._terminal.write(message.content)
                self._terminal.write()
        for event in view.events:
            if event.type == EventType.MODEL_COMPLETED:
                self._add_event_usage(event)
        if latest.status == RunStatus.RUNNING:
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
        self._saw_delta = False
        self._saw_reasoning = False
        self._reasoning_open = False
        with self._observability.start_span(TUI_TURN_SPAN) as span:
            try:
                await self._consume_with_live_controls(stream)
            except Exception as error:
                span.set_error(type(error).__name__)
                self._terminal.write(
                    f"运行失败: {type(error).__name__}（详细原因可通过 timeline 复现）",
                    style="red",
                )
                self._observability.increment(
                    TUI_TURN_FAILED_METRIC,
                    attributes={ERROR_TYPE: type(error).__name__},
                )
            finally:
                self._active_run_id = None

    async def _consume_with_live_controls(self, stream: AsyncIterator[AgentEvent]) -> None:
        queue: asyncio.Queue[AgentEvent | Exception | None] = asyncio.Queue()

        async def produce() -> None:
            try:
                async for event in stream:
                    await queue.put(event)
            except Exception as error:
                # Async generator failures happen in the producer Task. Forward them to the
                # consumer so it cannot wait forever on an empty event queue.
                await queue.put(error)
            else:
                await queue.put(None)

        producer = asyncio.create_task(produce())
        next_event = asyncio.create_task(queue.get())
        control = asyncio.create_task(self._terminal.read("[running] > "))
        try:
            while True:
                done, _ = await asyncio.wait(
                    {next_event, control}, return_when=asyncio.FIRST_COMPLETED
                )
                if next_event in done:
                    event = next_event.result()
                    if event is None:
                        await producer
                        break
                    if isinstance(event, Exception):
                        raise event
                    self._render_event(event)
                    next_event = asyncio.create_task(queue.get())
                if control in done:
                    try:
                        value = control.result().strip()
                    except KeyboardInterrupt:
                        value = "/cancel"
                    if value:
                        await self._handle_live_control(value)
                    control = asyncio.create_task(self._terminal.read("[running] > "))
        finally:
            for task in (producer, next_event, control):
                if not task.done():
                    task.cancel()
            await asyncio.gather(producer, next_event, control, return_exceptions=True)
        await self._after_stream()

    async def _handle_live_control(self, value: str) -> None:
        if self._active_run_id is None:
            self._terminal.write("Run 尚未建立，请稍后重试。")
            return
        self._terminal.write(f"↳ {value}", style="user")
        if value == "/cancel":
            await self._service.cancel(self._active_run_id)
            self._terminal.write("取消请求已持久化。")
        elif value.startswith("/steer "):
            await self._service.steer(self._active_run_id, value.removeprefix("/steer ").strip())
            self._terminal.write("纠偏已持久化。")
        elif value.startswith("/"):
            self._terminal.write("运行中仅支持 /cancel 和 /steer <correction>。")
        else:
            await self._service.steer(self._active_run_id, value)
            self._terminal.write("输入已作为纠偏持久化。")

    def _close_reasoning_block(self) -> None:
        if self._reasoning_open:
            self._terminal.write()
            self._reasoning_open = False

    def _render_event(self, event: AgentEvent) -> None:
        if event.type == EventType.RUN_STARTED:
            self._active_run_id = event.run_id
            self._latest_run_id = event.run_id
            self._conversation_id = event.resolved_conversation_id
            self._terminal.set_conversation(self._conversation_id)
            self._terminal.write(
                f"● run {str(event.run_id)[:8]}",
                style="dim",
            )
        elif event.type == EventType.MODEL_STARTED:
            self._saw_delta = False
            self._saw_reasoning = False
            self._close_reasoning_block()
        elif event.type == EventType.MESSAGE_DELTA:
            delta = str(event.payload.get("delta", ""))
            if event.payload.get("kind") == "reasoning":
                if not self._saw_reasoning:
                    self._terminal.write("Reasoning", style="dim")
                    self._saw_reasoning = True
                self._terminal.write(delta, end="", style="reasoning")
                self._reasoning_open = True
            else:
                self._close_reasoning_block()
                if not self._saw_delta:
                    self._terminal.write("Assistant", style="assistant")
                    self._saw_delta = True
                self._terminal.write(delta, end="")
        elif event.type == EventType.MESSAGE_COMPLETED:
            self._close_reasoning_block()
            if not self._saw_delta:
                self._terminal.write("Assistant", style="assistant")
                self._terminal.write(str(event.payload.get("content", "")), end="")
                self._saw_delta = True
            self._terminal.write()
        elif event.type == EventType.MODEL_COMPLETED:
            reasoning = event.payload.get("reasoning")
            if isinstance(reasoning, str) and reasoning and not self._saw_reasoning:
                self._terminal.write("Reasoning", style="dim")
                self._terminal.write(reasoning, style="reasoning")
                self._saw_reasoning = True
                self._reasoning_open = False
            self._add_event_usage(event)
        elif event.type == EventType.TOOL_PROPOSED:
            self._close_reasoning_block()
            call = cast(dict[str, Any], event.payload.get("call", {}))
            name = call.get("name", "tool")
            self._terminal.write(f"◇ {name}", style="yellow")
        elif event.type == EventType.TOOL_STARTED:
            self._terminal.write("  ↳ running", style="dim")
        elif event.type == EventType.TOOL_COMPLETED:
            self._terminal.write("  ✓ completed", style="green")
        elif event.type == EventType.TOOL_FAILED:
            self._terminal.write(_tool_failure_message(event), style="red")
        elif event.type == EventType.TOOL_APPROVAL_REQUIRED:
            preview = cast(dict[str, Any] | None, event.payload.get("preview"))
            if isinstance(preview, dict):
                self._terminal.write(str(preview.get("summary", "Approval required")))
                diff = preview.get("diff")
                if isinstance(diff, str) and diff:
                    self._terminal.show_diff(diff)
        elif event.type in {EventType.CONTEXT_COMPACTED, EventType.CONVERSATION_CONTEXT_COMPACTED}:
            self._terminal.write("◇ Context compacted from original messages", style="dim")
        elif event.type == EventType.RUN_COMPLETED:
            self._terminal.write("✓ Done", style="green")
        elif event.type == EventType.RUN_FAILED:
            self._terminal.write("✗ Run failed", style="red")
        elif event.type == EventType.RUN_CANCELLED:
            self._terminal.write("■ Cancelled", style="yellow")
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
            self._terminal.write("Run 已暂停，但没有可验证的动作预览。", style="red")
            return
        decision, scope = await self._read_approval_choice(preview)
        await self._consume_stream(
            self._service.stream_resume(
                view.state.run_id,
                decision,
                action_digest=preview.action_digest,
                scope=scope,
            )
        )

    async def _read_approval_choice(
        self, preview: ActionPreview
    ) -> tuple[ApprovalDecision, ApprovalScope]:
        conversation_allowed = (
            preview.details.get("risk_level") == RiskLevel.R1_WORKSPACE_WRITE.value
        )
        prompt = (
            "approve once/session or deny? [o/s/d] "
            if conversation_allowed
            else "approve once or deny? [o/d] "
        )
        allowed = {"o", "s", "d"} if conversation_allowed else {"o", "d"}
        while True:
            answer = (await self._terminal.read(prompt)).strip().lower()
            if answer not in allowed:
                choices = "o、s 或 d" if conversation_allowed else "o 或 d"
                self._terminal.write(f"请输入 {choices}。")
                continue
            if answer == "d":
                return ApprovalDecision.DENY, ApprovalScope.ONCE
            scope = ApprovalScope.CONVERSATION if answer == "s" else ApprovalScope.ONCE
            return ApprovalDecision.APPROVE, scope


def _scrollback_formatted_text(fragments: list[tuple[str, str]]) -> StyleAndTextTuples:
    """Keep the live-window gutter when committing completed lines to terminal scrollback."""

    result: StyleAndTextTuples = []
    at_line_start = True
    for style, text in fragments:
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
) -> None:
    """生产终端入口；输入和增量输出共享一个 Prompt Toolkit 渲染循环。"""

    terminal = PromptToolkitTerminal(state_dir)
    await terminal.start()
    try:
        await TerminalAgent(
            service,
            terminal,
            observability,
            workspace=workspace,
            model=model,
            instructions=instructions,
        ).run()
    finally:
        await terminal.stop()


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
