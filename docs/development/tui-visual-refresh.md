# TUI 视觉与交互优化记录

日期：2026-09-20

## 背景

原 TUI 能稳定处理流式输出、运行中输入、审批和恢复，但所有输出都使用同一种文本表现。传入
`TerminalPort.write(..., style=...)` 的语义样式没有被渲染，Workspace、模型、回复、工具事件和 Run
终态混在同一文本流中；输入区也只有一条全宽分隔线，长会话不易扫读。

第一次改动只增加了颜色、标题和状态栏，仍然是“彩色日志”，没有形成 coding agent 的输入组件和信息结构。
第二次改动重新查阅了
[Claude Code interactive mode](https://code.claude.com/docs/en/interactive-mode)、
[Claude Code status line](https://code.claude.com/docs/en/statusline) 和
[pi interactive mode](https://pi.dev/docs/latest/usage)，并按其共有结构重做：消息区、独立 Editor、输入
历史、autocomplete 和持久 Footer。没有复制其实现或引入新的前端框架。

## 改动

### 布局

- 删除占用消息区的常驻顶部标题。
- 输入区改为上下边框包围的独立 Editor，支持最多六行的动态高度。
- `Enter` 提交，`Alt+Enter` 或 `Ctrl+J` 插入换行。
- 输入提示使用 `❯`；运行中纠偏使用 `↳`；审批输入使用 `◆`。
- Editor 下方增加两行常驻 Footer：第一行显示 Workspace 和 Conversation 短 ID；第二行显示累计输入/
  输出 Token、`Ready`/`Working`/`Approval` 状态和右对齐模型名。
- 输出区继续有界保留最近 250,000 个字符，并自动跟随最新输出。
- 保留单个 Prompt Toolkit `Application`，避免多个渲染器争抢 Windows 终端。

### 输入、历史与命令

- 用户消息以铺满可用宽度的背景块回显，模型回复保持无背景正文，形成和 pi 类似的会话节奏。
- 上下方向键在首行/末行浏览持久化 Prompt 历史；多行文本内部仍按行移动。
- `/` 会立即在输入区下方展开命令列表并占用布局空间；继续输入会过滤，方向键选择，`Tab` 接受候选，`Enter` 执行。
- `/settings` 在输入区展开模型与会话权限入口；选择后使用现有 `/model`、`/permissions` 命令。
- 命令列表同时显示命令名和用途，不再要求用户先记住命令再调用 `/help`。
- `/resume <id>` 不再只显示“已恢复”，而是从 `AgentEvent` 投影重新渲染可见的用户与助手消息。
- `/resume` 会话列表保留 Conversation、状态和模型，并在下一行标出所属目录和最后一条用户消息。

### 会话滚动

- 全屏占满终端窗口，消息区使用输入区之外的剩余空间；输入框、命令菜单和 Footer 固定在窗口底部。
- 新输出默认自动跟随到底部，避免工具调用或模型回复写到可视区域之外。
- 不渲染额外的应用内滚动条；启用终端鼠标事件，消息区支持滚轮与触控板翻阅，`PgUp/PgDn` 翻页，`Ctrl+End` 回到最新消息。使用 `Shift+拖动` 选择终端文字。

### 内容层级

- Run、工具、完成、失败、取消和审批使用不同图标与语义色。
- `/help` 改为逐行命令说明，不再把全部命令压在一行。
- unified diff 对新增行、删除行和 hunk 标题分别着色。
- 模型切换、会话创建或恢复后，Footer 会立即更新。

### 主题

主题使用低饱和深色背景、蓝色主强调、绿色成功、黄色等待和红色错误。样式集中定义在
`PromptToolkitTerminal`，控制器仍只通过 `TerminalPort` 表达终端语义。

## 架构边界

- 未新增或修改任何 `AgentEvent`。
- 未改变 Runtime、Provider、Tool、Policy、审批、取消、纠偏或恢复语义。
- 未把终端内存状态升级为事实源；Footer、autocomplete 和输入历史仍是可丢弃的本地投影。
- 未引入 Textual、Node.js、WebView 或额外后台进程。
- `TerminalPort` 增加界面投影方法，用于显示用户消息块以及更新 Conversation 和 Token Footer；恢复数据仍
  来自 `AgentService` 返回的事件和投影。

## 涉及文件

- `src/my_agent/apps/tui.py`：Editor、历史导航、斜杠命令、Footer、消息布局和事件渲染。
- `tests/unit/test_tui.py`：覆盖布局启动、斜杠菜单、Footer、用户消息块、历史恢复和 diff 着色。
- `docs/development/tui-visual-refresh.md`：本记录。

## 验证

执行：

```powershell
uv run pytest tests/unit/test_tui.py -q
uv run ruff check src/my_agent/apps/tui.py tests/unit/test_tui.py
uv run pyright src/my_agent/apps/tui.py tests/unit/test_tui.py
```

本次结果：

- TUI 与 CLI 定向回归：20 passed；
- Ruff 全仓：通过；
- Pyright strict 全项目：0 errors、0 warnings；
- `git diff --check`：通过，仅提示 Windows 工作区的 LF/CRLF 转换策略；
- Prompt Toolkit 布局已通过 pipe input + dummy output 的无头启动、`/` autocomplete、增量写入和关闭测试。
- Windows PTY 真实启动通过：30 行终端中短会话、输入框与两行 Footer 连续占用 15 行，没有底部强制
  对齐产生的空白，也没有第二条应用内滚动条。

真实交互验收建议继续使用 Windows 终端运行：

```powershell
uv run my-agent --provider demo --model demo
```

重点检查中文与长行换行、流式回复、运行中纠偏、diff 审批、窗口缩放和退出后终端恢复。

## 2026-11-02 输入区修正

- 移除 Editor 的 `preferred=1`，由实际内容计算高度；中文、长行软换行与显式换行均会撑高输入区，最多六行。
- 超过六行时沿光标位置滚动；窗口宽度变化会重新换行，提交后收回单行。
- 命令列表从浮动层改为输入框下边线和 Footer 之间的布局项，最多显示六项，避免遮挡输入或状态信息。
- 新增 `/settings` 输入区菜单，复用模型和权限命令；菜单操作本身不向 Agent 提交消息。
- 回归覆盖实际渲染高度、中文换行、缩放、超长文本滚动、提交收回，以及菜单位置与键盘选择。
- 验证：TUI 与 CLI 定向回归 35 passed；相关文件 Ruff、`tui.py` Pyright 和差异空白检查通过。

## 2026-11-02 失败原因展示

- 原界面丢弃了 `run.failed.error`，仅输出 `Run failed`，也没有展示 `model.failed` 已保存的错误分类。
- 失败时显示 HTTP 状态码、模型、具体错误详情（含服务商提供的请求编号）、中文原因和处理建议，以及完整 Run ID。
- 支持历史事件中的 SDK 错误字符串；例如 HTTP 402 / `Insufficient Balance` 会说明余额或账户额度不足，并提示检查账户或切换模型。
- `model.failed` 先作为本地展示投影保留，仅在匹配的 `run.failed` 发生时展示，避免把运行中已自动恢复的失败当作最终结果；新模型调用会清除旧错误。
- 恢复失败的会话时重新展示最新运行的失败原因；流读取异常也显示具体原因。
- 错误文本限制展示长度，并过滤凭据字段和终端控制序列；不修改原始事件或模型重试策略。
- 验证：TUI、CLI 与账户额度回归 55 passed；Ruff、`tui.py` Pyright、差异空白检查通过。只读回放截图对应的历史失败运行，确认展示 HTTP 402、`Insufficient Balance`、请求编号和余额处理建议，无需再次调用模型。

## 2026-11-02 全屏与底部输入布局

- 使用全屏终端模式，上方消息区自动填满剩余高度，底部保留输入框与两行状态信息。
- 输入自动换行、六行上限和输入区命令菜单继续生效；窗口改变尺寸时重新计算布局。
- 全屏时完整消息保留在消息区，避免旧的外部 scrollback 打印流程清空全屏内容。
- `PgUp/PgDn` 翻阅消息；翻阅时新增内容保持阅读位置，`Ctrl+End` 回到底部并恢复跟随。
- 退出后恢复启动前的终端画面。
- 启动耗时另见 [启动诊断](startup-diagnosis-2026-11-02.md)。
- 验证：TUI 与 CLI 回归 47 passed；Ruff、`tui.py` Pyright 通过。Windows 原生 PTY 的 24 行窗口中，单行输入位于第 21 行，五行输入位于第 17–21 行，底部两行 Footer 保持固定；退出成功恢复原终端。

## 2026-11-03 消息历史滚动修复

- 全屏模式下旧设置仍为 `mouse_support=False`，终端滚轮没有送到消息区；恢复鼠标事件接收，并由消息窗口处理滚轮。
- 滚轮一次移动三个可视行，翻页按视口高度计算；位置包含逻辑行与行内折行，支持中文长消息和没有换行的长回复。
- 自动跟随时光标定位到末行末尾，修复超长单行回复只能看到开头的问题。
- 翻阅时新增消息保留阅读位置和未发送草稿，输入焦点与底部布局保持；滚回最下方或按 `Ctrl+End` 恢复跟随。
- Footer 显示 `↑历史` 提示；启动说明包含滚轮、翻页、回到最新和 `Shift+拖动` 选择文字的操作。
- 验证包含真实 SGR 鼠标输入、中文折行、连续滚轮、流式追加和窗口缩放；Windows 原生 PTY 中消息从第 83 行滚到第 80 行，输入框仍位于第 21 行，草稿和输入焦点保持。
