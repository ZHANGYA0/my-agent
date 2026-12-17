from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from prompt_toolkit.application.current import create_app_session, set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import to_formatted_text
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from my_agent.apps.tui import (
    ModelBinding,
    ModelOption,
    PromptToolkitTerminal,
    TerminalAgent,
    _markdown_fragments,
)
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
    RunStatus,
    SessionPermissionLevel,
)
from my_agent.observability.protocol import NoopObservability


class RecordingTerminal:
    def __init__(self) -> None:
        self.output: list[str] = []
        self.tool_rows: dict[str, int] = {}
        self.answer_draft = ""
        self.diffs: list[str] = []
        self.conversations: list[tuple[str, str, str, str]] = []
        self.selected_conversation: UUID | None = None
        self.context: tuple[Path, str] | None = None
        self.conversation_id: UUID | None = None
        self.user_messages: list[str] = []
        self.usage = [0, 0]
        self.model_choices: tuple[ModelOption, ...] = ()
        self.current_model: ModelOption | None = None
        self.selected_model: ModelOption | None = None
        self.model_names: list[str] = []
        self.level = SessionPermissionLevel.DEFAULT
        self.choices: list[str | None] = []
        self.menus: list[dict[str, str]] = []

    def set_permission_level(self, level: SessionPermissionLevel) -> None:
        self.level = level

    async def choose_permission(
        self,
        options: tuple[tuple[str, str], ...],
        *,
        title: str,
        current: str | None = None,
    ) -> str | None:
        self.menus.append(dict(options))
        return self.choices.pop(0) if self.choices else None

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

    def stream_answer(self, delta: str) -> None:
        self.answer_draft += delta

    def finish_answer(self, content: str | None = None) -> bool:
        draft = self.answer_draft
        self.answer_draft = ""
        if content is not None or draft:
            self.write(draft if content is None else content)
        return bool(draft)

    def update_tool(self, key: str, value: str, *, style: str) -> None:
        index = self.tool_rows.get(key)
        if index is None:
            self.tool_rows[key] = len(self.output)
            self.write(value, style=style)
        else:
            self.output[index] = value + "\n"

    def show_diff(self, diff: str) -> None:
        self.diffs.append(diff)

    def show_user_message(self, value: str) -> None:
        self.tool_rows.clear()
        self.user_messages.append(value)

    async def choose_conversation(
        self,
        rows: list[tuple[str, str, str, str]],
        current: UUID | None,
    ) -> UUID | None:
        self.conversations.extend(rows)
        return self.selected_conversation

    async def choose_model(
        self,
        models: tuple[ModelOption, ...],
        current: ModelOption | None,
    ) -> ModelOption | None:
        self.model_choices = models
        self.current_model = current
        return self.selected_model

    def set_model_names(self, names: Any) -> None:
        self.model_names = list(names)


class FixedCompactor:
    async def compact(self, items: list[ModelInputItem]) -> ContextCompactionResult:
        return ContextCompactionResult(
            replacement=ModelInputItem.message("user", "summary"),
            summary={"facts": [item.content or "" for item in items]},
            prompt_version="test-v1",
            compactor="test",
        )


class SizedOutput(DummyOutput):
    columns = 40
    rows = 24

    def get_size(self) -> Size:
        return Size(rows=self.rows, columns=self.columns)


def test_output_limit_warns_once_and_keeps_one_streaming_answer(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="test",
    )
    run_id = uuid4()
    sequence = [
        (EventType.MODEL_STARTED, {}),
        (EventType.MESSAGE_DELTA, {"delta": "first "}),
        (EventType.MODEL_COMPLETED, {"stop_reason": "output_limit", "warning": True}),
        (EventType.MODEL_STARTED, {"output_continuation": True}),
        (EventType.MESSAGE_DELTA, {"delta": "second "}),
        (EventType.MODEL_COMPLETED, {"stop_reason": "output_limit", "warning": False}),
        (EventType.MODEL_STARTED, {"output_continuation": True}),
        (EventType.MESSAGE_DELTA, {"delta": "last"}),
        (EventType.MESSAGE_COMPLETED, {"content": "first second last"}),
    ]
    for index, (kind, payload) in enumerate(sequence, 1):
        agent._render_event(AgentEvent(run_id=run_id, sequence=index, type=kind, payload=payload))
    assert len(terminal.output) == 2
    assert "单次输出达到上限" in terminal.output[0]
    assert terminal.output[1] == "first second last\n"
    assert not terminal.answer_draft


@pytest.mark.asyncio
async def test_model_command_lists_all_providers_and_marks_current_model(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="deepseek-flash",
        provider="deepseek",
        instructions="test",
        models=(
            ModelOption("coding-plan", "kimi-k3"),
            ModelOption("deepseek", "deepseek-flash"),
            ModelOption("deepseek", "deepseek-v4.1-flash"),
        ),
    )
    await agent.handle_input("/model")
    assert terminal.current_model == ModelOption("deepseek", "deepseek-flash")
    assert terminal.model_choices == (
        ModelOption("coding-plan", "kimi-k3"),
        ModelOption("deepseek", "deepseek-flash"),
        ModelOption("deepseek", "deepseek-v4.1-flash"),
    )
    assert terminal.context is None  # Cancelling preserves the current selection.


@pytest.mark.asyncio
async def test_model_command_validates_selection_and_never_sends_foreign_provider_model(
    tmp_path: Path,
) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="deepseek-flash",
        provider="deepseek",
        instructions="test",
        models=(
            ModelOption("coding-plan", "kimi-k3"),
            ModelOption("deepseek", "deepseek-flash"),
            ModelOption("deepseek", "deepseek-v4.1-flash"),
        ),
    )
    await agent.handle_input("/model deepseek/deepseek-v4.1-flash")
    assert terminal.context == (tmp_path, "deepseek/deepseek-v4.1-flash")
    await agent.handle_input("/model typo")
    assert terminal.context == (tmp_path, "deepseek/deepseek-v4.1-flash")
    await agent.handle_input("/model coding-plan/kimi-k3")
    assert terminal.context == (tmp_path, "deepseek/deepseek-v4.1-flash")
    assert "此入口不支持切换服务商" in "".join(terminal.output)
    await agent.handle_input("/model coding-plan/missing")
    assert "未找到模型或名称不明确" in "".join(terminal.output)


@pytest.mark.asyncio
async def test_model_command_without_catalog_explains_manual_selection(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="demo-model",
        provider="demo",
        instructions="test",
    )
    await agent.handle_input("/model")
    assert "models.json 尚未配置模型目录" in "".join(terminal.output)
    await agent.handle_input("/model manual-model")
    assert terminal.context == (tmp_path, "demo/manual-model")


@pytest.mark.asyncio
async def test_model_picker_switches_binding_and_keeps_original_on_error(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    old_service = cast(Any, object())
    new_service = cast(Any, object())
    requests: list[ModelOption] = []
    target = ModelOption("coding-plan", "kimi-k3")

    async def select(option: ModelOption) -> ModelBinding:
        requests.append(option)
        if option.provider == "unavailable":
            raise ValueError("Missing credential.")
        return ModelBinding(new_service, NoopObservability())

    agent = TerminalAgent(
        old_service,
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="deepseek-flash",
        provider="deepseek",
        instructions="test",
        models=(
            ModelOption("deepseek", "deepseek-flash"),
            target,
            ModelOption("unavailable", "test"),
        ),
        select_model=select,
    )
    terminal.selected_model = target
    await agent.handle_input("/model")
    assert requests == [target]
    assert terminal.context == (tmp_path, "coding-plan/kimi-k3")
    assert cast(Any, agent)._service is new_service
    terminal.selected_model = ModelOption("unavailable", "test")
    await agent.handle_input("/model")
    assert terminal.context == (tmp_path, "coding-plan/kimi-k3")
    assert cast(Any, agent)._service is new_service
    assert "切换模型失败" in "".join(terminal.output)


@pytest.mark.asyncio
async def test_model_picker_keyboard_scroll_confirm_and_escape(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    models = tuple(ModelOption("provider", f"model-{index}") for index in range(17))
    output = SizedOutput()
    output.rows = 18
    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=output):
            await terminal.start()
            task = asyncio.create_task(terminal.choose_model(models, models[15]))
            try:
                await asyncio.sleep(0.03)
                application = cast(Any, terminal)._application
                with set_app(application):
                    application._redraw()
                assert cast(Any, terminal)._picker_window.vertical_scroll > 0
                text = "".join(part[1] for part in cast(Any, terminal)._picker_text())
                assert "→ * provider/model-15" in text
                pipe_input.send_text("\x1b[B\r")
                assert await asyncio.wait_for(task, 2) == models[16]
                assert cast(Any, terminal)._inputs.empty()
                assert application.layout.has_focus(cast(Any, terminal)._input)
                task = asyncio.create_task(terminal.choose_model(models, models[16]))
                await asyncio.sleep(0.03)
                pipe_input.send_text("\x1b[A\x1b")
                assert await asyncio.wait_for(task, 2) is None
                assert cast(Any, terminal)._inputs.empty()
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await terminal.stop()


@pytest.mark.asyncio
async def test_history_picker_scrolls_selects_and_cancels_without_losing_draft(
    tmp_path: Path,
) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    ids = [uuid4() for _ in range(17)]
    rows = [
        (str(conversation_id), "completed", "demo", f"会话 {index}")
        for index, conversation_id in enumerate(ids)
    ]
    editor = cast(Any, terminal)._input
    editor.buffer.document = Document("unsent draft", len("unsent draft"))
    terminal.write("existing conversation")
    output = SizedOutput()
    output.columns = 120
    output.rows = 18
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=output):
            await terminal.start()
            task = asyncio.create_task(terminal.choose_conversation(rows, ids[15]))
            try:
                await asyncio.sleep(0.03)
                app = cast(Any, terminal)._application
                with set_app(app):
                    app._redraw()
                    window = cast(Any, terminal)._picker_window
                    assert window.vertical_scroll > 0
                    assert window.render_info.window_height == output.rows - 7
                    assert window.render_info._y_offset < editor.window.render_info._y_offset
                    assert editor.window.render_info._y_offset == output.rows - 4
                    screen_rows = app.renderer.last_rendered_screen.data_buffer
                    row = screen_rows[window.render_info._y_offset]
                    assert all("frame" not in cell.style for cell in row.values())
                    assert (
                        cast(Any, terminal)
                        ._style.get_attrs_for_style_str("class:command-menu.selected")
                        .bgcolor
                        == ""
                    )
                    output.rows = 30
                    app._redraw()
                    assert window.render_info.window_height == output.rows - 7
                    assert editor.window.render_info._y_offset == output.rows - 4
                text = "".join(part[1] for part in cast(Any, terminal)._picker_text())
                assert "→ * 会话 15" in text
                assert str(ids[15])[:8] in text
                pipe.send_text("\x1b[B\r")
                assert await asyncio.wait_for(task, 2) == ids[16]
                assert app.layout.has_focus(editor)
                assert editor.buffer.text == "unsent draft"

                task = asyncio.create_task(terminal.choose_conversation(rows, ids[16]))
                await asyncio.sleep(0.03)
                pipe.send_text("\x1b")
                assert await asyncio.wait_for(task, 2) is None
                assert editor.buffer.text == "unsent draft"
                assert cast(Any, terminal)._inputs.empty()
                with set_app(app):
                    app._redraw()
                    visible = app.renderer.last_rendered_screen.visible_windows
                    assert cast(Any, terminal)._output in visible
                assert cast(Any, terminal)._output_text == "existing conversation\n"
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await terminal.stop()


@pytest.mark.asyncio
async def test_exact_model_argument_is_not_replaced_by_another_providers_completion(
    tmp_path: Path,
) -> None:
    terminal = PromptToolkitTerminal(
        tmp_path,
        model_names=("coding-plan/shared-model", "deepseek/shared-model"),
    )
    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=DummyOutput()):
            await terminal.start()
            try:
                editor = cast(Any, terminal)._input.buffer
                text = "/model shared-model"
                editor.document = Document(text, len(text))
                editor.start_completion(select_first=False)
                for _ in range(100):
                    if editor.complete_state is not None:
                        break
                    await asyncio.sleep(0.01)
                assert editor.complete_state is not None
                pipe_input.send_text("\r")
                assert await asyncio.wait_for(terminal.read("you> "), 2) == text
            finally:
                await terminal.stop()


@pytest.mark.asyncio
async def test_model_selection_is_blocked_while_approval_is_pending(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    target = ModelOption("coding-plan", "kimi-k3")
    terminal.selected_model = target
    selected: list[ModelOption] = []

    async def get(_run_id: UUID) -> Any:
        return SimpleNamespace(state=SimpleNamespace(status=RunStatus.PAUSED))

    async def select(option: ModelOption) -> ModelBinding:
        selected.append(option)
        raise AssertionError("Pending runs cannot switch provider.")

    agent = TerminalAgent(
        cast(Any, SimpleNamespace(get=get)),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        provider="deepseek",
        model="deepseek-flash",
        instructions="test",
        models=(target,),
        select_model=select,
    )
    cast(Any, agent)._latest_run_id = uuid4()
    await agent.handle_input("/model")
    assert selected == []
    assert terminal.context is None
    assert "请先完成或取消待处理的运行" in "".join(terminal.output)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["retry", "recover"])
async def test_existing_run_controls_rebind_original_provider_even_for_same_model_id(
    tmp_path: Path,
    operation: str,
) -> None:
    terminal = RecordingTerminal()
    run_id = uuid4()
    operations: list[str] = []
    selections: list[ModelOption] = []

    async def get(_run_id: UUID) -> Any:
        return SimpleNamespace(
            state=SimpleNamespace(model="shared-model", status=RunStatus.COMPLETED),
            events=[
                AgentEvent(
                    run_id=run_id,
                    sequence=1,
                    type=EventType.RUN_STARTED,
                    payload={"provider": "deepseek", "model": "shared-model"},
                )
            ],
        )

    async def stream(_run_id: UUID) -> Any:
        operations.append(operation)
        yield AgentEvent(run_id=run_id, sequence=2, type=EventType.RUN_COMPLETED)

    saved_service = cast(Any, SimpleNamespace(get=get, stream_retry=stream, stream_recover=stream))

    async def select(option: ModelOption) -> ModelBinding:
        selections.append(option)
        return ModelBinding(saved_service, NoopObservability())

    agent = TerminalAgent(
        cast(Any, SimpleNamespace(get=get)),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        provider="coding-plan",
        model="shared-model",
        instructions="test",
        select_model=select,
    )
    cast(Any, agent)._latest_run_id = run_id
    await agent.handle_input("/retry" if operation == "retry" else f"/recover {run_id}")
    assert selections == [ModelOption("deepseek", "shared-model")]
    assert terminal.context == (tmp_path, "deepseek/shared-model")
    assert operations == [operation]


def test_model_argument_completion_filters_current_provider_models(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(
        tmp_path,
        model_names=("deepseek-flash", "deepseek-v4.1-flash"),
    )
    completer = cast(Any, terminal)._input.buffer.completer
    document = Document("/model v4.1", cursor_position=len("/model v4.1"))
    completions = list(completer.get_completions(document, None))
    assert [completion.text for completion in completions] == ["deepseek-v4.1-flash"]
    assert completions[0].start_position == -len("v4.1")
    document = Document("/model ", cursor_position=len("/model "))
    assert len(list(completer.get_completions(document, None))) == 2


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
    terminal.write("  ✓ completed", style="green")
    terminal.show_user_message("hello")
    terminal.add_usage(input_tokens=1_500, output_tokens=240)
    terminal.show_diff("@@ -1 +1 @@\n-old\n+new\n")

    footer = "".join(text for _, text in cast(Any, terminal)._footer_text())
    fragments = cast(Any, terminal)._output_fragments

    assert str(tmp_path)[:50] in footer
    assert "deepseek-v4-pro" in footer
    assert "↑1.5k ↓240" in footer
    assert ("class:success", "  ✓ completed\n") in fragments
    assert any(style == "class:user.message" and "hello" in text for style, text in fragments)
    assert ("class:error", "-old\n") in fragments
    assert ("class:success", "+new\n") in fragments


def test_transcript_shows_content_without_redundant_labels(tmp_path: Path) -> None:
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
    events: list[tuple[EventType, dict[str, Any]]] = [
        (EventType.RUN_STARTED, {}),
        (EventType.MESSAGE_DELTA, {"delta": "\nlet me think\n", "kind": "reasoning"}),
        (EventType.MESSAGE_DELTA, {"delta": "\n\nthen verify  ", "kind": "reasoning"}),
        (EventType.TOOL_PROPOSED, {"call": {"name": "web_search", "call_id": "search"}}),
        (EventType.TOOL_STARTED, {"call": {"name": "web_search", "call_id": "search"}}),
        (EventType.TOOL_COMPLETED, {"call": {"name": "web_search", "call_id": "search"}}),
        (EventType.MESSAGE_DELTA, {"delta": "answer"}),
        (EventType.MESSAGE_COMPLETED, {"content": "answer"}),
        (EventType.MESSAGE_DELTA, {"delta": "unfinished reasoning", "kind": "reasoning"}),
        (EventType.RUN_CANCELLED, {}),
    ]
    for sequence, (event_type, payload) in enumerate(events, start=1):
        cast(Any, agent)._render_event(
            AgentEvent(run_id=run_id, sequence=sequence, type=event_type, payload=payload)
        )

    fragments = cast(Any, terminal)._output_fragments
    assert "".join(text for _, text in fragments) == (
        "let me think\nthen verify\n\n✓ web_search\nanswer\nunfinished reasoning\n\n已取消\n"
    )
    assert ("class:reasoning", "let me think") in fragments
    assert ("", "answer") in fragments


def test_parallel_tool_rows_update_their_own_status_and_keep_failure_details(
    tmp_path: Path,
) -> None:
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
    events: list[tuple[EventType, str, dict[str, Any]]] = [
        (EventType.TOOL_PROPOSED, "first", {}),
        (EventType.TOOL_PROPOSED, "second", {}),
        (EventType.TOOL_COMPLETED, "second", {}),
        (EventType.TOOL_FAILED, "first", {"error_summary": "Request timed out."}),
    ]
    for sequence, (event_type, call_id, details) in enumerate(events, start=1):
        cast(Any, agent)._render_event(
            AgentEvent(
                run_id=run_id,
                sequence=sequence,
                type=event_type,
                payload={"call": {"name": "web_search", "call_id": call_id}, **details},
            )
        )
    assert cast(Any, terminal)._output_text == (
        "✗ web_search failed: Request timed out.\n✓ web_search\n"
    )


def test_terminal_formats_markdown_while_answer_streams(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    terminal.write("thinking", style="reasoning")
    formatted = cast(Any, terminal)._output_formatted_text
    first = "## 推荐方案\n\n建议坐**"
    terminal.stream_answer(first)
    assert "".join(text for _, text in formatted()) == "thinking\n推荐方案\n\n建议坐**\n"

    rest = (
        "高铁**。\n\n"
        "| 车次 | 到达 |\n| --- | --- |\n| G269 | 深圳北 |\n\n"
        "- 预订车票\n\n> 核对时间\n\n```sh\necho hi\n```"
    )
    terminal.stream_answer(rest)

    fragments = formatted()
    rendered = "".join(text for _, text in fragments)
    assert rendered.startswith("thinking\n推荐方案\n")
    assert ("class:reasoning", "thinking\n") in fragments
    assert ("bold", "推荐方案") in fragments
    assert ("bold", "高铁") in fragments
    assert rendered.count("建议坐高铁") == 1
    assert "车次" in rendered and "深圳北" in rendered and "| --- |" not in rendered
    assert "• 预订车票" in rendered and "核对时间" in rendered
    assert "echo hi" in rendered and "```" not in rendered
    assert cast(Any, terminal)._output_cursor_position() == (0, rendered.count("\n"))

    terminal.finish_answer(first + rest)
    assert formatted() == fragments


@pytest.mark.parametrize("width", [32, 80, 132])
def test_markdown_table_wraps_long_cells_without_losing_content(width: int) -> None:
    headers = ["方式", "耗时", "成本", "评价"]
    cells = [
        "上海虹桥经过多个站点到达深圳北",
        "最快6小时35分以及其他车次完整时间",
        "二等座票价900至940元",
        "优先选择准点率高班次充足并且全部说明都应该显示",
    ]
    source = "| " + " | ".join(headers) + " |\n|---|---|---|---|\n| " + " | ".join(cells) + " |\n"
    rendered = "".join(fragment[1] for fragment in _markdown_fragments(source, width))
    expected = Counter(character for character in "".join(headers + cells) if character.isalnum())
    assert Counter(character for character in rendered if character.isalnum()) == expected
    assert all(get_cwidth(line) <= width for line in rendered.splitlines())
    assert "…" not in rendered


@pytest.mark.parametrize(
    "source",
    [
        "**温差10℃以上**",
        "| 温度 |\n|---|\n| 10℃以上 |",
    ],
)
def test_celsius_display_does_not_overlap_following_text(tmp_path: Path, source: str) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    terminal.stream_answer(source)
    fragments = cast(Any, terminal)._output_formatted_text()
    rendered = "".join(fragment[1] for fragment in fragments)
    assert "10°C以上" in rendered
    assert "℃" not in rendered
    terminal.finish_answer(source)
    assert cast(Any, terminal)._output_formatted_text() == fragments


@pytest.mark.asyncio
async def test_markdown_link_shows_only_label_and_opens_on_click(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    opened: asyncio.Queue[str] = asyncio.Queue()
    monkeypatch.setattr("webbrowser.open", opened.put_nowait)
    url = "https://example.com/article"
    source = f"来源: [官方网站]({url})"
    terminal.stream_answer(source)
    formatted = cast(Any, terminal)._output_formatted_text
    assert "".join(fragment[1] for fragment in formatted()) == "来源: 官方网站\n"
    terminal.finish_answer(source)

    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=SizedOutput()):
            await terminal.start()
            try:
                app = cast(Any, terminal)._application
                with set_app(app):
                    app._redraw()
                    rows = app.renderer.last_rendered_screen.data_buffer
                    x, y = next(
                        (x, y)
                        for y, row in rows.items()
                        for x, cell in row.items()
                        if cell.char == "官" and "underline" in cell.style.split()
                    )
                assert opened.empty()
                pipe.send_text(f"\x1b[<0;{x + 1};{y + 1}m")
                assert await asyncio.wait_for(opened.get(), 1) == url
            finally:
                await terminal.stop()


def test_slash_opens_filtered_command_completions(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    completer = cast(Any, terminal)._input.buffer.completer

    all_commands = list(completer.get_completions(Document("/"), cast(Any, None)))
    filtered = list(completer.get_completions(Document("/res"), cast(Any, None)))

    assert len(all_commands) >= 10
    assert {item.text for item in filtered} == {"/resume"}
    assert filtered[0].display_meta_text == "List or restore conversations"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "height"),
    [("short", 1), ("x" * 100, 3), ("中文" * 30, 4), ("a\nb\nc", 3), ("x" * 500, 6)],
)
async def test_input_height_follows_wrapped_content(
    tmp_path: Path,
    text: str,
    height: int,
) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    editor = cast(Any, terminal)._input
    editor.buffer.document = Document(text, len(text))
    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=SizedOutput()):
            await terminal.start()
            try:
                application = cast(Any, terminal)._application
                with set_app(application):
                    application._redraw()
                    assert editor.window.render_info.window_height == height
            finally:
                await terminal.stop()


@pytest.mark.asyncio
async def test_command_menu_renders_flat_rows_below_editor(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    output = SizedOutput()
    output.columns = 100
    editor = cast(Any, terminal)._input
    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=output):
            await terminal.start()
            try:
                application = cast(Any, terminal)._application
                pipe_input.send_text("/")
                state = None
                for _ in range(100):
                    state = editor.buffer.complete_state
                    if state is not None:
                        break
                    await asyncio.sleep(0.01)
                assert state is not None
                total = len(state.completions)
                with set_app(application):
                    application._redraw()
                    first_row = editor.window.render_info._y_offset + 2
                    rows = application.renderer.last_rendered_screen.data_buffer
                    assert "".join(rows[first_row][x].char for x in range(11)) == "→ /settings"
                    assert "".join(rows[first_row][x].char for x in range(25, 43)) == (
                        "Open settings menu"
                    )
                    assert "class:command-menu.selected" in rows[first_row][0].style
                    assert all(
                        "completion-menu" not in cell.style for cell in rows[first_row].values()
                    )
                    assert "".join(rows[first_row + 5][x].char for x in range(8)).strip() == (
                        f"(1/{total})"
                    )

                    output.columns = 40
                    editor.buffer.go_to_completion(total - 1)
                    application._redraw()
                    rows = application.renderer.last_rendered_screen.data_buffer
                    assert "".join(rows[first_row + 4][x].char for x in range(7)) == "→ /exit"
                    assert "".join(rows[first_row + 5][x].char for x in range(9)).strip() == (
                        f"({total}/{total})"
                    )
                pipe_input.send_text("\r")
                assert await asyncio.wait_for(terminal.read("you> "), timeout=1) == "/exit"
            finally:
                await terminal.stop()


@pytest.mark.asyncio
async def test_wrapped_input_resizes_scrolls_and_shrinks_after_submit(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    output = SizedOutput()
    text = "x" * 100
    editor = cast(Any, terminal)._input
    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=output):
            await terminal.start()
            try:
                application = cast(Any, terminal)._application
                with set_app(application):
                    editor.buffer.document = Document(text, len(text))
                    application._redraw()
                    assert editor.window.render_info.window_height == 3
                    output.columns = 80
                    application._redraw()
                    assert editor.window.render_info.window_height == 2
                    long_text = "中" * 500
                    editor.buffer.document = Document(long_text, len(long_text))
                    application._redraw()
                    assert editor.window.render_info.window_height == 6
                    assert editor.window.vertical_scroll_2 > 0
                    editor.buffer.cursor_position = 0
                    application._redraw()
                    assert editor.window.vertical_scroll_2 == 0
                    editor.buffer.validate_and_handle()
                    application._redraw()
                    assert editor.window.render_info.window_height == 1
                assert await asyncio.wait_for(terminal.read("you> "), timeout=1) == long_text
            finally:
                await terminal.stop()


@pytest.mark.asyncio
async def test_settings_opens_choices_in_editor_without_submitting(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=DummyOutput()):
            await terminal.start()
            try:
                pipe_input.send_text("/settings\r")
                state = None
                for _ in range(100):
                    state = cast(Any, terminal)._input.buffer.complete_state
                    if state is not None and {c.text for c in state.completions} == {
                        "/model",
                        "/permissions",
                    }:
                        break
                    await asyncio.sleep(0.01)
                assert state is not None
                assert {c.text for c in state.completions} == {"/model", "/permissions"}
                assert cast(Any, terminal)._inputs.empty()
                pipe_input.send_text("\x1b[B\r")
                assert await asyncio.wait_for(terminal.read("you> "), timeout=1) == "/model"
            finally:
                await terminal.stop()


def test_output_follows_latest_without_application_scrollbar(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    for index in range(40):
        terminal.write(f"line {index}")

    last_line = cast(Any, terminal)._output_line_count() - 1
    assert cast(Any, terminal)._output_cursor_line == last_line
    assert not hasattr(terminal, "_scrollbar")


@pytest.mark.asyncio
async def test_fullscreen_output_stays_in_message_area(tmp_path: Path) -> None:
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
            assert "keep me in scrollback" in live
            assert "still streaming" in live
            assert committed == ""
            assert application.mouse_support()
            await terminal.stop()


@pytest.mark.asyncio
async def test_fullscreen_editor_stays_at_bottom_when_output_and_window_change(
    tmp_path: Path,
) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    terminal.write("my-agent")
    output = SizedOutput()
    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=output):
            await terminal.start()
            try:
                app = cast(Any, terminal)._application
                assert app.full_screen
                with set_app(app):
                    for rows, text, message in [
                        (24, "", ""),
                        (24, "", "short response\n"),
                        (24, "x" * 100, ""),
                        (40, "x" * 100, ""),
                        (15, "", "line\n" * 50),
                    ]:
                        output.rows = rows
                        editor = cast(Any, terminal)._input
                        editor.buffer.document = Document(text, len(text))
                        terminal.write(message, end="")
                        app._redraw()
                        info = editor.window.render_info
                        assert info._y_offset + info.window_height + 3 == rows
                        assert cast(Any, terminal)._output.render_info._y_offset == 0
                        assert "my-agent" in cast(Any, terminal)._output_text
            finally:
                await terminal.stop()


@pytest.mark.asyncio
async def test_fullscreen_history_can_scroll_without_moving_editor(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    for index in range(100):
        terminal.write(f"line {index}")
    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=SizedOutput()):
            await terminal.start()
            try:
                app = cast(Any, terminal)._application
                with set_app(app):
                    app._redraw()
                    initial = cast(Any, terminal)._output.vertical_scroll
                pipe_input.send_text("\x1b[5~")  # Page Up
                for _ in range(100):
                    if cast(Any, terminal)._output_cursor_line < 100:
                        break
                    await asyncio.sleep(0.01)
                with set_app(app):
                    app._redraw()
                    assert cast(Any, terminal)._output.vertical_scroll < initial
                    editor_info = cast(Any, terminal)._input.window.render_info
                    assert editor_info._y_offset == 20
                anchor = cast(Any, terminal)._output_cursor_line
                terminal.stream_answer("## new output while reading")
                with set_app(app):
                    app._redraw()
                    assert cast(Any, terminal)._output_cursor_line == anchor
                pipe_input.send_text("\x1b[1;5F")  # Ctrl+End
                for _ in range(100):
                    if cast(Any, terminal)._output_cursor_line == 101:
                        break
                    await asyncio.sleep(0.01)
                assert cast(Any, terminal)._output_cursor_line == 101
                with set_app(app):
                    app._redraw()
                    info = cast(Any, terminal)._output.render_info
                    assert "".join(text for _, text in info.ui_content.get_line(100)) == (
                        "new output while reading"
                    )
            finally:
                await terminal.stop()


@pytest.mark.asyncio
async def test_mouse_wheel_scrolls_history_and_preserves_draft_and_reading_position(
    tmp_path: Path,
) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    for index in range(100):
        terminal.write(f"message {index}")
    editor = cast(Any, terminal)._input
    editor.buffer.document = Document("unsent draft", len("unsent draft"))
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=SizedOutput()):
            await terminal.start()
            try:
                app = cast(Any, terminal)._application
                with set_app(app):
                    app._redraw()
                    original_top = cast(Any, terminal)._output.vertical_scroll
                pipe.send_text("\x1b[<64;5;5M")
                for _ in range(100):
                    if not cast(Any, terminal)._follow_output:
                        break
                    await asyncio.sleep(0.01)
                with set_app(app):
                    app._redraw()
                    assert cast(Any, terminal)._output.vertical_scroll == original_top - 3
                    assert app.layout.has_focus(editor)
                    assert editor.buffer.text == "unsent draft"
                    assert editor.window.render_info._y_offset == 20
                    terminal.write("arrived while reading")
                    app._redraw()
                    assert cast(Any, terminal)._output.vertical_scroll == original_top - 3
                pipe.send_text("\x1b[<65;5;5M" * 5)
                for _ in range(100):
                    if cast(Any, terminal)._follow_output:
                        break
                    await asyncio.sleep(0.01)
                assert cast(Any, terminal)._follow_output
                assert editor.buffer.text == "unsent draft"
            finally:
                await terminal.stop()


@pytest.mark.asyncio
async def test_wrapped_message_scrolls_by_visible_rows_with_mouse_and_pageup(
    tmp_path: Path,
) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    terminal.write("中文历史消息" * 180, end="")
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=SizedOutput()):
            await terminal.start()
            try:
                app = cast(Any, terminal)._application
                with set_app(app):
                    app._redraw()
                    window = cast(Any, terminal)._output
                    initial_wrap = window.vertical_scroll_2
                    assert initial_wrap > 20
                pipe.send_text("\x1b[<64;5;5M")
                for _ in range(100):
                    if not cast(Any, terminal)._follow_output:
                        break
                    await asyncio.sleep(0.01)
                with set_app(app):
                    app._redraw()
                    assert window.vertical_scroll == 0
                    assert window.vertical_scroll_2 == initial_wrap - 3
                pipe.send_text("\x1b[5~")
                for _ in range(100):
                    await asyncio.sleep(0.01)
                    with set_app(app):
                        app._redraw()
                        if window.vertical_scroll_2 < initial_wrap - 3:
                            break
                assert window.vertical_scroll_2 == initial_wrap - 3 - 18
                pipe.send_text("\x1b[1;5F")
                for _ in range(100):
                    if cast(Any, terminal)._follow_output:
                        break
                    await asyncio.sleep(0.01)
                with set_app(app):
                    app._redraw()
                    assert window.vertical_scroll_2 == initial_wrap
            finally:
                await terminal.stop()


@pytest.mark.asyncio
async def test_resize_while_reading_wrapped_history_clamps_viewport(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    terminal.write("中文历史消息" * 180, end="")
    output = SizedOutput()
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=output):
            await terminal.start()
            try:
                app = cast(Any, terminal)._application
                with set_app(app):
                    app._redraw()
                    window = cast(Any, terminal)._output
                    initial_wrap = window.vertical_scroll_2
                    cast(Any, terminal)._scroll_output(-1, lines=3)
                    app._redraw()
                    assert not cast(Any, terminal)._follow_output
                    output.columns = 4000
                    app._redraw()
                    assert window.vertical_scroll == window.vertical_scroll_2 == 0
                    assert cast(Any, terminal)._follow_output
                    output.columns = 40
                    app._redraw()
                    assert window.vertical_scroll_2 == initial_wrap
                    info = cast(Any, terminal)._input.window.render_info
                    assert info._y_offset == 20
            finally:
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
    assert "approval scope is invalid" in output


@pytest.mark.asyncio
@pytest.mark.parametrize("risk", [RiskLevel.R1_WORKSPACE_WRITE, RiskLevel.R2_EXTERNAL_OR_COMMAND])
async def test_approval_prompt_accepts_session_scope(tmp_path: Path, risk: RiskLevel) -> None:
    terminal = RecordingTerminal()
    terminal.choices = ["conversation"]
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="safe",
    )
    preview = ActionPreview(
        summary="Use this tool.",
        details={"risk_level": risk.value, "tool": "example"},
        action_digest="0" * 64,
    )
    decision, scope = await cast(Any, agent)._read_approval_choice(preview)
    assert decision == ApprovalDecision.APPROVE
    assert scope == ApprovalScope.CONVERSATION
    assert list(terminal.menus[0]) == ["once", "conversation", "conversation_all", "deny"]
    assert "different arguments" in terminal.menus[0]["conversation"]
    assert terminal.menus[0]["conversation_all"].startswith("Allow all R1/R2 tools")


@pytest.mark.asyncio
async def test_r3_approval_prompt_rejects_session_scope(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    terminal.choices = ["once"]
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
        details={"risk_level": RiskLevel.R3_DESTRUCTIVE.value},
        action_digest="0" * 64,
    )

    decision, scope = await cast(Any, agent)._read_approval_choice(preview)

    assert decision == ApprovalDecision.APPROVE
    assert scope == ApprovalScope.ONCE
    assert terminal.menus[0] == {"once": "Allow once", "deny": "Deny"}


@pytest.mark.asyncio
async def test_slash_menu_opens_session_permissions_with_one_down(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="safe",
    )
    ui = cast(Any, terminal)
    menu_ready = asyncio.Event()
    picker_ready = asyncio.Event()
    permission_set = asyncio.Event()

    def after_render(_app: Any) -> None:
        if ui._input.buffer.complete_state is not None:
            menu_ready.set()
        if ui._picker_options:
            picker_ready.set()
        if ui._permission_level == SessionPermissionLevel.FULL:
            permission_set.set()

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedOutput()):
        await terminal.start()
        ui._application.after_render += after_render
        task = asyncio.create_task(agent.run())
        try:
            pipe.send_text("/")
            await asyncio.wait_for(menu_ready.wait(), 2)
            rows = ui._input.buffer.complete_state.completions
            assert rows[1].text == "/permissions"
            assert rows[1].display_meta_text == "Manage session permissions"
            pipe.send_text("\x1b[B\r")
            await asyncio.wait_for(picker_ready.wait(), 2)
            assert [opt.value for opt in ui._picker_options] == ["default", "trusted", "full"]
            assert ui._picker_title.startswith("Session permissions")
            assert [opt.label.split(" · ")[0] for opt in ui._picker_options] == [
                "Default",
                "Auto-approve R1",
                "Auto-approve R1/R2",
            ]
            assert "Esc Back" in ui._picker_help()
            pipe.send_text("\x1b[B\x1b[B\r")
            await asyncio.wait_for(permission_set.wait(), 2)
            assert ui._input.text == ""
            assert ui._conversation_id is None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await terminal.stop()


@pytest.mark.asyncio
async def test_f2_and_approval_menu_keyboard_navigation(tmp_path: Path) -> None:
    terminal = PromptToolkitTerminal(tmp_path)
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="safe",
    )
    preview = ActionPreview(
        summary="Check preview",
        details={"risk_level": RiskLevel.R2_EXTERNAL_OR_COMMAND.value},
        action_digest="0" * 64,
    )
    ui = cast(Any, terminal)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=SizedOutput()):
        await terminal.start()
        try:
            pipe.send_text("draft\x1bOQ")
            trigger = await asyncio.wait_for(terminal.read("you> "), 2)
            pick = asyncio.create_task(agent.handle_input(trigger))
            await asyncio.sleep(0.05)
            assert len(ui._picker_options) == 3
            pipe.send_text("\x1b[B\x1b[B\r")
            await asyncio.wait_for(pick, 2)
            assert ui._input.text == "draft"
            assert ui._permission_level == SessionPermissionLevel.FULL
            await agent.handle_input("/new")
            assert ui._permission_level == SessionPermissionLevel.DEFAULT
            terminal.write(preview.summary)
            for keys, expected in [
                ("\x1b[B\x1b[B\r", (ApprovalDecision.APPROVE, ApprovalScope.CONVERSATION_ALL)),
                ("\x1b", (ApprovalDecision.DENY, ApprovalScope.ONCE)),
            ]:
                approval = asyncio.create_task(cast(Any, agent)._read_approval_choice(preview))
                await asyncio.sleep(0.05)
                assert len(ui._picker_options) == 4
                assert "Esc Deny" in ui._picker_help()
                assert ui._output in ui._application.layout.visible_windows
                pipe.send_text(keys)
                assert await asyncio.wait_for(approval, 2) == expected
            assert ui._inputs.empty()
        finally:
            await terminal.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke_target", ["write_text_file", "all", "menu", "preselect"])
async def test_session_permissions_can_be_listed_reused_revoked_and_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    revoke_target: str,
) -> None:
    from my_agent.domain.models import ModelRequest, ModelResponse, ToolCall

    responses = [
        response
        for index in range(1, 4)
        for response in (
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id=f"write-{index}",
                        name="write_text_file",
                        arguments={"path": f"note-{index}.txt", "content": str(index)},
                    )
                ]
            ),
            ModelResponse(final_text="done"),
        )
    ]

    class Provider:
        name = "scripted"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            return responses.pop(0)

    monkeypatch.setattr(
        "my_agent.composition.bootstrap.build_provider", lambda *a, **kw: Provider()
    )
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        auto_approve_workspace_writes=False,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
    )
    container = await build_container(settings)
    terminal = RecordingTerminal()
    if revoke_target == "preselect":
        terminal.choices = ["trusted", "full", "default", "deny"]
    elif revoke_target == "menu":
        terminal.choices = ["conversation_all", "default", "deny"]
    else:
        terminal.choices = ["conversation", None, "deny"]
    agent = TerminalAgent(
        container.service,
        terminal,
        container.observability,
        workspace=tmp_path,
        model=settings.resolved_model,
        instructions="test",
    )
    try:
        if revoke_target == "preselect":
            await agent.handle_input("/permissions")
        await agent.handle_input("first")
        assert (tmp_path / "note-1.txt").is_file()
        conversation_id = terminal.conversation_id
        assert conversation_id is not None
        if revoke_target == "preselect":
            assert terminal.level == SessionPermissionLevel.TRUSTED
            await agent.handle_input("/permissions")
        if revoke_target in {"menu", "preselect"}:
            assert terminal.level == SessionPermissionLevel.FULL
            await agent.handle_input("/new")
            assert terminal.level == SessionPermissionLevel.DEFAULT
            await agent.handle_input(f"/resume {conversation_id}")
            assert terminal.level == SessionPermissionLevel.FULL
        else:
            await agent.handle_input("/permissions")
            assert "write_text_file (v1)" in terminal.menus[-1]["revoke:write_text_file"]
        await agent.handle_input("second")
        assert (tmp_path / "note-2.txt").is_file()
        prompts = 0 if revoke_target == "preselect" else 1
        assert sum("once" in menu for menu in terminal.menus) == prompts
        if revoke_target in {"menu", "preselect"}:
            await agent.handle_input("/permissions")
            assert terminal.level == SessionPermissionLevel.DEFAULT
        else:
            await agent.handle_input("/permissions revoke missing_tool")
            assert "No active approval found" in "".join(terminal.output)
            await agent.handle_input(f"/permissions revoke {revoke_target}")
        assert await container.service.list_authorizations(conversation_id) == []
        await agent.handle_input("third")
        assert sum("once" in menu for menu in terminal.menus) == prompts + 1
        assert not (tmp_path / "note-3.txt").exists()
        await agent.handle_input("/new")
        await agent.handle_input("/permissions")
        assert list(terminal.menus[-1]) == ["default", "trusted", "full"]
    finally:
        await container.close()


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


@pytest.mark.parametrize(
    ("category", "status", "message", "guidance"),
    [
        ("account_quota", 402, "Insufficient Balance", "余额"),
        ("authentication", 401, "Invalid API key", "密钥"),
        ("rate_limit", 429, "Rate limit exceeded", "稍后"),
        ("invalid_request", 404, "Model does not exist", "模型名称"),
        ("transient", 503, "Service unavailable", "稍后"),
        ("fatal", 402, "Insufficient Balance", "余额"),
    ],
)
def test_terminal_failure_shows_provider_reason_and_guidance(
    tmp_path: Path,
    category: str,
    status: int,
    message: str,
    guidance: str,
) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test-model",
        instructions="test",
    )
    run_id = uuid4()
    error = f"ModelProviderError: APIStatusError: Error code: {status} - " + str(
        {
            "error": {"message": message, "request_id": "request-fixture"},
        }
    )
    cast(Any, agent)._render_event(
        AgentEvent(
            run_id=run_id,
            sequence=1,
            type=EventType.MODEL_FAILED,
            payload={"error": error, "category": category, "attempts": 1},
        )
    )
    assert not terminal.output  # A failed attempt can still be retried by the runtime.
    cast(Any, agent)._render_event(
        AgentEvent(
            run_id=run_id,
            sequence=2,
            type=EventType.RUN_FAILED,
            payload={"error": error},
        )
    )
    output = "".join(terminal.output)
    assert f"HTTP {status}" in output
    assert message in output
    assert "request-fixture" in output
    assert guidance in output
    assert "test-model" in output
    assert str(run_id) in output
    assert output.count(message) == 1


def test_terminal_failure_displays_run_error_without_model_failure(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="test",
    )
    cast(Any, agent)._render_event(
        AgentEvent(
            run_id=uuid4(),
            sequence=1,
            type=EventType.RUN_FAILED,
            payload={"error": "Model returned neither a final answer nor a tool call."},
        )
    )
    assert "Model returned neither a final answer nor a tool call." in "".join(terminal.output)


def test_terminal_failure_bounds_text_and_removes_credentials_and_controls(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="test",
    )
    cast(Any, agent)._render_event(
        AgentEvent(
            run_id=uuid4(),
            sequence=1,
            type=EventType.RUN_FAILED,
            payload={
                "error": "\x1b[31mBad request\x1b[0m "
                + str(
                    {
                        "api_key": "fixture-secret",
                        "Authorization": "Bearer fixture-token",
                    }
                )
                + " x" * 5000
            },
        )
    )
    output = "".join(terminal.output)
    assert "Bad request" in output
    assert "fixture-secret" not in output
    assert "fixture-token" not in output
    assert "\x1b" not in output
    assert len(output) < 3000


def test_model_failure_from_another_run_does_not_change_failure_reason(tmp_path: Path) -> None:
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        cast(Any, None),
        terminal,
        NoopObservability(),
        workspace=tmp_path,
        model="test",
        instructions="test",
    )
    cast(Any, agent)._render_event(
        AgentEvent(
            run_id=uuid4(),
            sequence=1,
            type=EventType.MODEL_FAILED,
            payload={"error": "old quota error", "category": "account_quota"},
        )
    )
    cast(Any, agent)._render_event(
        AgentEvent(
            run_id=uuid4(),
            sequence=1,
            type=EventType.RUN_FAILED,
            payload={"error": "Current stream ended unexpectedly."},
        )
    )
    output = "".join(terminal.output)
    assert "Current stream ended unexpectedly." in output
    assert "余额" not in output
    assert "old quota error" not in output


@pytest.mark.asyncio
async def test_provider_failure_visible_live_and_after_restoring_conversation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from my_agent.domain.models import ModelRequest, ModelResponse
    from my_agent.models.errors import ModelProviderError, ProviderErrorKind

    class Provider:
        name = "offline-quota-fixture"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            raise ModelProviderError(
                "APIStatusError: Error code: 402 - Insufficient Balance (request_id: fixture-id)",
                kind=ProviderErrorKind.ACCOUNT_QUOTA,
                retryable=False,
                attempts=1,
            )

    def provider_factory(*_args: Any, **_kwargs: Any) -> Provider:
        return Provider()

    monkeypatch.setattr("my_agent.composition.bootstrap.build_provider", provider_factory)
    container = await build_container(
        Settings(
            provider="demo",
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
        )
    )
    terminal = RecordingTerminal()
    agent = TerminalAgent(
        container.service,
        terminal,
        container.observability,
        workspace=tmp_path,
        model="fixture",
        instructions="test",
    )
    try:
        await agent.handle_input("hi")
        output = "".join(terminal.output)
        assert "HTTP 402" in output
        assert "Insufficient Balance" in output
        assert "余额" in output
        conversation_id = terminal.conversation_id
        assert conversation_id is not None
        terminal.output.clear()
        await agent.handle_input(f"/resume {conversation_id}")
        restored_output = "".join(terminal.output)
        assert "HTTP 402" in restored_output
        assert restored_output.count("Insufficient Balance") == 1
        assert "fixture-id" in restored_output
    finally:
        await container.close()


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
        assert "✓ Done" not in "".join(terminal.output)
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_terminal_cancels_active_tool_and_allows_follow_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from my_agent.domain.models import ModelRequest, ModelResponse, ToolCall
    from my_agent.tools.builtin.files import ReadTextFileTool

    started = asyncio.Event()
    stopped = asyncio.Event()
    controls: asyncio.Queue[str] = asyncio.Queue()

    class Provider:
        name = "offline-cancel-test"
        calls = 0

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.calls += 1
            if self.calls == 1:
                return ModelResponse(
                    tool_calls=[
                        ToolCall(
                            call_id="blocking-read",
                            name="read_text_file",
                            arguments={"path": "fixture.txt"},
                        ),
                    ]
                )
            return ModelResponse(final_text="Follow-up accepted.")

    async def read_file(self: ReadTextFileTool, arguments: Any, context: Any) -> str:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        raise AssertionError("The blocked tool should be interrupted.")

    class LiveTerminal(RecordingTerminal):
        async def read(self, prompt: str) -> str:
            return await controls.get()

    provider = Provider()
    monkeypatch.setattr(
        "my_agent.composition.bootstrap.build_provider",
        lambda *_a, **_kw: provider,
    )
    monkeypatch.setattr(ReadTextFileTool, "execute", read_file)
    (tmp_path / "fixture.txt").write_text("local fixture", encoding="utf-8")
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
    )
    container = await build_container(settings)
    terminal = LiveTerminal()
    agent = TerminalAgent(
        container.service,
        terminal,
        container.observability,
        workspace=tmp_path,
        model=settings.resolved_model,
        instructions=settings.instructions,
    )
    turn = asyncio.create_task(agent.handle_input("read the fixture"))
    try:
        await asyncio.wait_for(started.wait(), 5)
        controls.put_nowait("/cancel")
        await asyncio.wait_for(turn, 5)
        assert stopped.is_set()
        assert provider.calls == 1
        assert terminal.output[-2:] == ["◇ read_text_file\n", "已取消\n"]
        assert "运行失败" not in "".join(terminal.output)
        conversation_id = terminal.conversation_id
        assert conversation_id is not None
        history = await container.service.get_conversation(conversation_id)
        cancelled = await container.service.get(history.conversation.latest_run.run_id)
        assert cancelled.state.status == RunStatus.CANCELLED
        assert cancelled.events[-2].type == EventType.TOOL_FAILED
        assert cancelled.events[-2].payload["error_code"] == "execution_interrupted"
        assert cancelled.events[-1].type == EventType.RUN_CANCELLED

        await asyncio.wait_for(agent.handle_input("continue"), 5)
        assert "Follow-up accepted.\n" in terminal.output
    finally:
        if not turn.done():
            turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        await container.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery", ["streamed", "completed-only", "silent"])
async def test_terminal_shows_tool_batch_preamble_once_before_tool_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    delivery: str,
) -> None:
    from collections.abc import AsyncIterator

    from my_agent.domain.models import ModelRequest, ModelResponse, ModelStreamEvent, ToolCall

    note = "我先核对两个配置文件的覆盖关系。"
    for filename in ("defaults.toml", "local.toml"):
        (tmp_path / filename).write_text("enabled = true\n", encoding="utf-8")

    class Provider:
        name = "offline-tool-preamble"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            raise AssertionError("This fixture must use the streaming provider port")

        async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
            if any(item.kind == "tool_result" for item in request.items):
                yield ModelStreamEvent.completed(ModelResponse(final_text="核对完成。"))
                return
            if delivery == "streamed":
                yield ModelStreamEvent.text_delta(note[:10])
                yield ModelStreamEvent.text_delta(note[10:])
            yield ModelStreamEvent.completed(
                ModelResponse(
                    final_text=None if delivery == "silent" else note,
                    tool_calls=[
                        ToolCall(
                            call_id=f"read-{filename}",
                            name="read_text_file",
                            arguments={"path": filename},
                        )
                        for filename in ("defaults.toml", "local.toml")
                    ],
                )
            )

    monkeypatch.setattr(
        "my_agent.composition.bootstrap.build_provider",
        lambda *a, **kw: Provider(),
    )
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
        await agent.handle_input("比较默认和本地配置")
        output = "".join(terminal.output)
        tool_label = "✓ read_text_file\n"
        assert output.count(tool_label) == 2
        assert output.endswith("核对完成。\n")
        if delivery == "silent":
            assert output.startswith(tool_label)
        else:
            assert output.startswith(f"{note}\n{tool_label}")
            assert output.count(note) == 1
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_terminal_displays_deepseek_reasoning_and_text_before_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from my_agent.domain.models import ModelRequest, ModelResponse, ModelStreamEvent
    from my_agent.models.providers.openai import OpenAIResponsesProvider

    release_text = asyncio.Event()
    release_completion = asyncio.Event()
    reasoning_visible = asyncio.Event()
    text_visible = asyncio.Event()
    answer = "**streaming answer** " + ("details " * 40).rstrip()

    async def raw_stream(self: Any, request: ModelRequest) -> Any:
        yield ModelStreamEvent.reasoning_delta("thinking now")
        await release_text.wait()
        yield ModelStreamEvent.text_delta(answer)
        await release_completion.wait()
        yield ModelStreamEvent.completed(ModelResponse(reasoning="thinking now", final_text=answer))

    class LiveTerminal(RecordingTerminal):
        def write(self, value: str = "", *, end: str = "\n", style: str | None = None) -> None:
            super().write(value, end=end, style=style)
            if value == "thinking now":
                reasoning_visible.set()

        def stream_answer(self, delta: str) -> None:
            super().stream_answer(delta)
            if self.answer_draft == answer:
                text_visible.set()

    monkeypatch.setattr(OpenAIResponsesProvider, "stream", raw_stream)
    settings = Settings(
        provider="deepseek",
        deepseek_api_key="unused",
        workspace=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
    )
    container = await build_container(settings)
    terminal = LiveTerminal()
    agent = TerminalAgent(
        container.service,
        terminal,
        container.observability,
        workspace=tmp_path,
        model=settings.resolved_model,
        instructions="test",
    )
    turn = asyncio.create_task(agent.handle_input("hello"))
    try:
        await asyncio.wait_for(reasoning_visible.wait(), timeout=5)
        assert not turn.done()
        assert "Assistant" not in "".join(terminal.output)
        release_text.set()
        await asyncio.wait_for(text_visible.wait(), timeout=5)
        assert not turn.done()
        assert "".join(terminal.output) == "thinking now\n\n"
        release_completion.set()
        await asyncio.wait_for(turn, timeout=5)
        assert "".join(terminal.output) == f"thinking now\n\n{answer}\n"

        conversation_id = terminal.conversation_id
        assert conversation_id is not None
        restored_terminal = PromptToolkitTerminal(tmp_path)
        restored_agent = TerminalAgent(
            container.service,
            restored_terminal,
            container.observability,
            workspace=tmp_path,
            model=settings.resolved_model,
            instructions="test",
        )
        await restored_agent.handle_input(f"/resume {conversation_id}")
        fragments = cast(Any, restored_terminal)._output_formatted_text()
        history = "".join(text for _, text in fragments)
        assert "─ Conversation history ─\n" in history
        assert "thinking now\n\nstreaming answer " in history
        assert history.count("streaming answer") == 1
        assert "**streaming answer**" not in history
        assert ("bold", "streaming answer") in fragments
    finally:
        if not turn.done():
            turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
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
        terminal.selected_conversation = UUID(conversation_id)
        await agent.handle_input("/resume")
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
