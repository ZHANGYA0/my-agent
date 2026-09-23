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
- `/` 会立即打开浮动命令列表；继续输入会过滤，方向键选择，`Tab` 接受候选。
- 命令列表同时显示命令名和用途，不再要求用户先记住命令再调用 `/help`。
- `/resume <id>` 不再只显示“已恢复”，而是从 `AgentEvent` 投影重新渲染可见的用户与助手消息。
- `/resume` 会话列表保留 Conversation、状态和模型，并在下一行标出所属目录和最后一条用户消息。

### 会话滚动

- 短会话中输出区按内容高度增长，输入框紧跟最后一条消息；内容超过终端可用高度后才形成滚动视口。
- 新输出默认自动跟随到底部，避免工具调用或模型回复写到可视区域之外。
- 不渲染应用内滚动条，也不启用 Prompt Toolkit 鼠标捕获；滚轮、拖动和历史浏览统一交给 Windows
  Terminal 等宿主终端的系统滚动条。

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
