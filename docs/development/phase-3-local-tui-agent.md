# Phase 3：本地 TUI Agent 与真实工作区

本文记录 Phase 3 的实现边界、逐里程碑验收证据和保留风险。统一功能范围仍以
[`roadmap.md`](roadmap.md) 为唯一事实来源；本文不另建需求清单。

## 已冻结的本地产品边界

- 用户在项目目录运行 `my-agent`；Python TUI、本地 Runtime、Tool/Policy/Sandbox 和 SQLite
  EventStore 位于同一进程，不依赖 localhost HTTP、Web UI 或自有云 Runtime。
- TUI 只调用 `AgentService` 应用端口并消费 `AgentEvent`。Provider SDK、SQLAlchemy、工具实现和
  Runtime 具体类型不进入 TUI 控制器。
- 会话库是用户目录 `~/.my-agent/events.db`，所有工作区共用。`/resume` 默认列出全部会话并标出所属目录；在另一个目录里恢复并继续会被拒绝。终端 history 仍在 `<workspace>/.my-agent/`，该目录被 Git 忽略。
  当前目录的规范绝对路径只用于本机边界检查和终端提示，不进入普通 Trace/Metric 或模型上下文。
- 会话、Run、审批和上下文仍由 append-only AgentEvent 重建。TUI 内存只保存当前选择和显示游标，
  关闭后可丢弃。
- 工作区写入在 TUI 入口强制关闭自动批准。Prompt、摘要、网页和项目指令均不能改变 Policy。
- 采用单个 Prompt Toolkit 应用负责异步输入、history、Windows 终端兼容、增量输出、diff 和会话列表；
  输出区与输入区共享渲染循环，不引入 Node Runtime、GUI 或新服务。

## 3.1 本地产品边界与 TUI 技术切片（完成）

### 用户能力

- `my-agent` 或 `my-agent tui` 启动交互终端，默认绑定当前目录，也支持 `--workspace`。
- 真实 AgentEvent 流直接显示模型增量、工具阶段、上下文压缩和 Run 终态。
- 同一个终端可以建立 Conversation 并继续 follow-up；`/resume` 从 SQLite 重建本地会话列表。
- 运行中的独立输入作为 steering，`/steer` 和 `/cancel` 走既有 Runtime 竞态与持久化语义。

### 原理与事件

本切片没有增加新的领域事件。工作区边界最终复用 `run.started.workspace_path`：TUI 的数据库本身按
规范工作区隔离，事件只保存相对路径 `.`，避免新增包含绝对路径的 `workspace.bound` 事实。
`message.delta`、`steering.requested`、`run.cancelled` 和现有审批事件足以表达终端交互事实。

应用层新增流式 `stream_start/follow_up/resume/recover/retry` 端口，以及从全部事件现场重建的
`list_conversations`。这些方法不缓存状态，也不复制 Runtime 判断。

新增观测：`my_agent.tui.session.started/ended`、`my_agent.tui.turn` 和失败计数；属性只记录低敏错误
类型，不记录绝对路径、用户输入、文件正文、diff 或 Secret。

### 冻结真实任务

1. 在已有代码库连续询问、恢复并切换模型。
2. 定位缺陷、读取文件、提出 patch、审阅 diff、执行测试并根据失败继续修复。
3. 对需要隔离的 Python/浏览器/Docker 工具执行审批、取消和重启恢复。

### 验收证据

- 模拟：`tests/unit/test_tui.py` 使用真实 SQLite、真实 Runtime 和 demo Provider 验证两轮会话及列表重建。
- 真实本机：Windows PowerShell PTY 中执行 `uv run my-agent tui --provider demo --model demo`，中文输入、
  流式输出和 `/exit` 成功。
- 真实故障发现：首轮 PTY 暴露跨 Task 消费 async generator 导致 OpenTelemetry context detach 失败；
  改为单一 producer Task + 事件队列后复测无错误。复现入口为上述 PTY 命令。
- 跳过：3.1 不调用真实 Provider、不执行容器和文件副作用；这些属于后续里程碑而非本切片完成证据。

## 3.2 连续会话 TUI（完成）

- 支持 `/new`、`/resume`、`/model`、`/compact`、`/retry`、`/recover`、`/undo`、运行中
  `/steer`/普通纠偏输入、`/cancel` 和 `/exit`。
- `/compact` 追加 `operation=compact` 控制 Run，并只从仍可见的原始 message event 生成一个一级摘要段；
  没有达到完整 segment 时只记录控制 Run，不伪造压缩成功。
- Prompt Toolkit 的输出区与输入区共享一个 Application 渲染循环；Provider 事件由单一 producer Task 消费，
  避免 OpenTelemetry context 跨 Task 关闭。异常显示类型和可复现入口，不显示 Secret。
- 真实 Windows PTY 已验证中文/Unicode、流式输出、关闭重启、会话列表、按 ID 恢复和 follow-up；真实
  DeepSeek 会话 `e16b7ff5-f1a7-43dd-868e-0659aaecf028` 在本地 SQLite 重启后恢复 4 条可见消息。

## 3.3 真实 Workspace 与代码理解（完成）

- TUI 使用规范且必须存在的目录。会话写入共用的 `~/.my-agent/events.db`，只能在同一个工作区绑定中恢复。
- 根 `AGENTS.md` 有 64 KiB 上限并明确不能授予权限。`.gitignore` 规则应用于列表和搜索。
- `.git`、`.my-agent`、`.ssh`、`.gnupg`、真实 `.env`、私钥和常见凭据文件默认不可被模型工具读取或
  改写；`.env.example/sample/template` 仍可作为项目材料。
- raw text 限 1 MB 且拒绝 NUL 二进制；结构化 inspect 继续沿用既有 10 MiB/100 页和输出上限。
- `Path.resolve` 后再校验根目录，Windows junction/symlink、绝对路径和 `..` 都不能逃逸。

## 3.4 文件修改、diff 与审批（完成）

- TUI 入口强制关闭 workspace 自动写入，真实 DeepSeek 写 `hello.txt` 时先显示 unified diff，用户输入
  `o` 后才产生 `tool.started`；落盘字节真实核验为 `7068617365332D6F6B0A`。
- 可信 preview 新增目标 preimage SHA-256，并进入 action digest。Runtime 执行时从 restricted
  `tool.action_previewed` 取出前置条件；审批后文件发生变化会失败并要求新 diff。
- 写入使用同目录临时文件、flush/fsync 和 `os.replace`，保留 UTF-8 BOM、CRLF/LF 和原权限；临时文件
  在成功或失败后清理。既有 undo、幂等和崩溃恢复语义不变。

## 3.5 Git、命令、测试与 Sandbox 闭环（完成）

- 普通 `run_command` 保持无 shell argv、受控 cwd/env、输出/超时限制和 R2 审批。commit/push、危险 Git、
  install/uninstall 和删除命令被普通入口拒绝，必须使用 `run_high_risk_command` R3 契约并完成两次确认。
- LocalProcessSandbox 在超时和 Task 取消时结束进程树；Windows 使用 `taskkill /T /F`，POSIX 使用独立
  session/process group。container backend 仍是显式配置，启动失败不会降级到 local。
- 两轮真实 DeepSeek 代码任务均完成仓库浏览、失败测试、批准 diff、通过测试、Artifact 和未提交 Git
  状态；两轮真实文件任务和两轮真实 headless browser 隔离任务也全部通过。
- 真实 Docker Desktop 29.7.2（Linux/overlayfs）完成 3 个 container backend 集成测试：工作区写入与
  Artifact 导出、无网络与超时、Task 取消后无遗留容器，全部通过且未降级到 local backend。
- 宿主曾因 9 月 14 日遗留 AF_UNIX socket reparse point 返回 WinError 1920。重启后底层
  `CreateFile(FILE_FLAG_OPEN_REPARSE_POINT)` 仍确认对象不可访问；停止 Docker 后原子改名隔离
  `Docker/run` 与 `docker-secrets-engine` 两个运行时目录，保留原目录可回滚。Docker 随后重建 socket，
  `docker desktop status` 为 running。复现入口是 Docker `backend.error.json` 和显式设置
  `MY_AGENT_TEST_DOCKER=docker` 的 container 集成测试。

## 后续里程碑状态

| 里程碑 | 状态 | 关闭前必须获得的证据 |
|---|---|---|
| 3.2 连续会话 TUI | 完成 | 真实 Windows PTY + DeepSeek 的流式、恢复、follow-up 和控制入口通过 |
| 3.3 真实 Workspace 与代码理解 | 完成 | ignore/AGENTS/敏感文件/路径/大小边界和真实读取通过 |
| 3.4 文件修改、diff 与审批 | 完成 | 原子写、preimage、diff digest、拒绝/恢复和真实批准写入通过 |
| 3.5 Git、命令、测试与 Sandbox | 完成 | local/browser/真实代码任务与 3 个真实 Docker container 测试通过 |
| 3.6 本地 Agent 阶段验收 | 完成 | wheel 隔离安装、两轮任务、全量门禁与 Docker 复验通过 |

## 3.6 本地 Agent 阶段验收（完成）

- 版本提升到 `0.3.0`。wheel 构建后使用独立 `UV_TOOL_DIR/UV_TOOL_BIN_DIR` 安装 61 个运行依赖，
  从安装产物真实启动 `my-agent --help` 和 demo TUI，并完成一轮消息。
- 安装验收发现宽泛 Typer 版本会造成环境差异，依赖上界收紧到已验证的 `<0.27.2`；`--help` 和不存在
  workspace 都有确定性 CLI 回归测试，后者不会进入 Runtime。
- Ruff 全仓通过、Pyright strict 0 错误；显式启用真实 Docker 的完整测试为 286 passed、5 skipped。
  Docker 的 3 项测试已通过真实 Linux container 复验，不再属于跳过项；剩余 skip 是未配置真实
  PostgreSQL 的 4 项和当前 Windows 无法创建 symlink 的 1 项，未冒充真实通过。
- 真实 DeepSeek `deepseek-v4-pro`：代码修复两轮、文件数据两轮、headless browser 两轮全部 `passed=true`；
  真实 TUI 完成 diff 审批写入、读取、连续追问、退出和 SQLite 重启恢复。
- Phase 3 冻结 Eval 数据集为 `phase3_local_agent_cases_v1.json`，三类任务均要求连续两轮和确定性成功条件。
- 真实用户终端复验发现 Rich 对每个模型 delta 主动 flush 时，Prompt Toolkit 的活动输入提示重绘会擦除
  尚未换行的早期 token；临时改用 stdout 行缓冲虽避免丢字，却使单行回复只能在换行或完成后显示。
  最终修复改为单个 Prompt Toolkit Application 管理有界输出区和输入区，delta 直接更新输出 Document，
  由 30ms 最小重绘间隔合并刷新；输出投影最多保留最近 250,000 字符，事实事件不受影响。单元测试覆盖
  无换行 delta 与不中断输入，真实 DeepSeek Windows PTY 已观察到 `[running]` 状态下正文多次增长，之后
  才出现 `run.completed`，确认是用户可见的真实流式输出而非终态一次性打印。本改动不新增 AgentEvent、
  Runtime 权限或敏感遥测字段。
- 后续真实 `pwd` 任务发现 TUI 对 R2 命令错误展示了会话级 `s` 授权选项；Runtime 正确拒绝该授权，但
  producer Task 的异常未传回事件消费队列，界面会永久等待。TUI 现只对 R1 Workspace 写入提供 `s`，
  R2/R3 只允许单次批准或拒绝；producer 异常进入前台错误路径，不再形成空队列死等。
- `tool.failed` 现在直接显示工具名、受控 `error_summary` 和错误类型，例如找不到 Windows 可执行文件时
  显示 `run_command failed: The executable or file was not found. [FileNotFoundError]`。原始异常正文仍只留在
  敏感事件中，避免把 Secret 或任意工具输出直接回显。真实 DeepSeek Windows PTY 已验证
  `pwd` 失败、改用 `cmd /c cd`、再次审批和成功完成的整条路径；相关 31 项测试通过，完整非容器回归为
  287 passed、8 skipped，其中 3 个 Docker 用例因本轮 Docker Desktop 未运行而明确跳过，未改写的
  container backend 继续沿用本阶段关闭时 3/3 的真实证据。
