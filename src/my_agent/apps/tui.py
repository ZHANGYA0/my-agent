"""本地交互式终端 adapter。

TUI 只消费 :class:`AgentService` 的应用端口与 AgentEvent；它不直接调用 Provider、
Tool、数据库或 Runtime 实现，也不保存可影响恢复语义的第二份状态。
"""

# ruff: noqa: RUF001, RUF002

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Protocol, cast
from uuid import UUID

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Dimension, HSplit, Layout, Window
from prompt_toolkit.widgets import TextArea

from my_agent.application.service import AgentService
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import (
    ActionPreview,
    ApprovalDecision,
    ApprovalScope,
    RiskLevel,
    RunStatus,
)
from my_agent.observability.protocol import Observability


class TerminalPort(Protocol):
    """TUI 控制器需要的最小终端端口，便于无伪终端的确定性测试。"""

    async def read(self, prompt: str) -> str: ...

    def write(self, value: str = "", *, end: str = "\n", style: str | None = None) -> None: ...

    def show_diff(self, diff: str) -> None: ...

    def show_conversations(self, rows: list[tuple[str, str, str, str]]) -> None: ...


class PromptToolkitTerminal:
    """由单个 Prompt Toolkit 应用协调输入和增量输出的终端实现。"""

    _MAX_OUTPUT_CHARS = 250_000

    def __init__(self, state_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        self._inputs: asyncio.Queue[str] = asyncio.Queue()
        self._prompt = "you> "
        self._output_text = ""
        self._output = TextArea(
            text="",
            read_only=True,
            focusable=False,
            scrollbar=True,
            wrap_lines=True,
            height=Dimension(min=4, preferred=16, max=24),
            style="class:output",
        )
        self._input = TextArea(
            text="",
            multiline=False,
            prompt=lambda: self._prompt,
            history=FileHistory(str(state_dir / "history")),
            accept_handler=self._accept_input,
            style="class:input",
        )
        bindings = KeyBindings()

        @bindings.add("c-c")
        def _cancel_or_clear_input(_event: object) -> None:
            self._input.buffer.reset()
            value = "/cancel" if self._prompt.startswith("[running]") else ""
            if value:
                self._inputs.put_nowait(value)

        @bindings.add("c-d")
        def _exit(_event: object) -> None:
            self._inputs.put_nowait("/exit")

        self._bindings = bindings
        self._application: Application[None] | None = None
        self._application_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """启动唯一的终端渲染循环。"""

        if self._application_task is not None:
            return
        application: Application[None] = Application(
            layout=Layout(
                HSplit(
                    [
                        self._output,
                        Window(height=1, char="─", style="class:separator"),
                        self._input,
                    ]
                ),
                focused_element=self._input,
            ),
            key_bindings=self._bindings,
            full_screen=False,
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

    async def stop(self) -> None:
        """结束渲染循环并保留最后一屏输出。"""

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
        self._prompt = prompt
        if self._application is not None:
            self._application.invalidate()
        return await self._inputs.get()

    def write(self, value: str = "", *, end: str = "\n", style: str | None = None) -> None:
        del style
        self._append_output(value + end)

    def show_diff(self, diff: str) -> None:
        self._append_output(f"Proposed change\n{diff or '(empty diff)'}\n")

    def show_conversations(self, rows: list[tuple[str, str, str, str]]) -> None:
        lines = ["Local conversations", "Conversation | Status | Model | Last user message"]
        for row in rows:
            lines.append(" | ".join(row))
        self._append_output("\n".join(lines) + "\n")

    def _accept_input(self, buffer: Buffer) -> bool:
        self._inputs.put_nowait(buffer.text)
        return False

    def _append_output(self, value: str) -> None:
        self._output_text += value
        if len(self._output_text) > self._MAX_OUTPUT_CHARS:
            self._output_text = self._output_text[-self._MAX_OUTPUT_CHARS :]
        self._output.buffer.set_document(
            Document(self._output_text, cursor_position=len(self._output_text)),
            bypass_readonly=True,
        )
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
        self._exit_requested = False

    async def run(self) -> None:
        """运行单个本地 TUI session；关闭后全部可恢复状态仍来自事件库。"""

        self._terminal.write("my-agent local TUI", style="bold cyan")
        self._terminal.write(f"workspace: {self._workspace}")
        self._terminal.write(f"model: {self._model}  (/help 查看命令)")
        self._observability.increment("my_agent.tui.session.started")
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
        self._observability.increment("my_agent.tui.session.ended")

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
                "/new  /resume [conversation-id]  /model [name]  /compact  /retry  "
                "/recover [run-id]  /undo  /cancel  /steer <correction>  /exit"
            )
        elif name == "/new":
            self._conversation_id = None
            self._latest_run_id = None
            self._terminal.write("已开始新会话。")
        elif name == "/resume":
            await self._resume_conversation(argument)
        elif name == "/model":
            if argument:
                self._model = argument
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
                await self._consume_stream(
                    self._service.stream_compact(self._conversation_id)
                )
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
                    item.preview,
                )
                for item in summaries
                if item.workspace_path in {"", "."}
            ]
            if rows:
                self._terminal.show_conversations(rows)
            else:
                self._terminal.write("当前工作区没有历史会话。")
            return
        try:
            conversation_id = UUID(raw_id)
            view = await self._service.get_conversation(conversation_id)
        except (KeyError, ValueError):
            self._terminal.write("未找到该会话或 ID 无效。")
            return
        latest = view.conversation.latest_run
        if latest.workspace_path not in {"", "."}:
            self._terminal.write("拒绝恢复：会话绑定的工作区与当前 TUI 根目录不匹配。")
            return
        self._conversation_id = conversation_id
        self._latest_run_id = latest.run_id
        self._model = latest.model or self._model
        self._terminal.write(
            f"已恢复 {conversation_id}（{len(view.conversation.messages)} 条可见消息）。"
        )
        if latest.status == RunStatus.RUNNING:
            self._terminal.write("检测到中断的运行, 正在从 AgentEvent 恢复。")
            await self._consume_stream(self._service.stream_recover(latest.run_id))

    async def _start_message(self, value: str) -> None:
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
        with self._observability.start_span("my_agent.tui.turn") as span:
            try:
                await self._consume_with_live_controls(stream)
            except Exception as error:
                span.set_error(type(error).__name__)
                self._terminal.write(
                    f"运行失败: {type(error).__name__}（详细原因可通过 timeline 复现）",
                    style="red",
                )
                self._observability.increment(
                    "my_agent.tui.turn.failed", attributes={"error.type": type(error).__name__}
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

    def _render_event(self, event: AgentEvent) -> None:
        if event.type == EventType.RUN_STARTED:
            self._active_run_id = event.run_id
            self._latest_run_id = event.run_id
            self._conversation_id = event.resolved_conversation_id
            self._terminal.write(f"run {str(event.run_id)[:8]} started", style="dim")
        elif event.type == EventType.MESSAGE_DELTA:
            self._terminal.write(str(event.payload.get("delta", "")), end="")
            self._saw_delta = True
        elif event.type == EventType.MESSAGE_COMPLETED:
            if not self._saw_delta:
                self._terminal.write(str(event.payload.get("content", "")), end="")
            self._terminal.write()
        elif event.type == EventType.TOOL_PROPOSED:
            call = cast(dict[str, Any], event.payload.get("call", {}))
            name = call.get("name", "tool")
            self._terminal.write(f"tool proposed: {name}", style="yellow")
        elif event.type == EventType.TOOL_STARTED:
            self._terminal.write("tool started", style="dim")
        elif event.type == EventType.TOOL_COMPLETED:
            self._terminal.write("tool completed", style="green")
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
            self._terminal.write("context compacted from original-message sources", style="dim")
        elif event.type in {
            EventType.RUN_COMPLETED,
            EventType.RUN_FAILED,
            EventType.RUN_CANCELLED,
            EventType.RUN_PAUSED,
        }:
            self._terminal.write(event.type.value, style="dim")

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
