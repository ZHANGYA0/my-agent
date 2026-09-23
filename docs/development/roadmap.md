# 项目路线图

本文是项目阶段定义、当前状态和退出标准的唯一事实来源。技术调研、README 和完成记录只能引用
本文，不再各自定义另一套 Phase。

路线图采用渐进建设：早期阶段只实现验证下一步所需的最小能力，后续阶段再扩展为完整产品和治理
体系。某项能力从早期开始建设，不代表它的最终形态必须在早期一次完成。

项目北极星是建设一个能力强大、可控、可验证的通用 Agent，在研究、文件与数据处理、编码和 Web
任务上对标 ChatGPT 的用户体验与任务完成能力。这里的“对标”不是复制 ChatGPT 的全部产品形态或
后台基础设施，而是在同类真实任务上比较完成率、正确性、证据、产物质量、可控性、延迟和成本。
自 2026-09-20 起，目标产品形态调整为本地单进程 TUI Agent：Agent Loop、会话、append-only AgentEvent、
上下文、Policy、工具和工作区运行在用户电脑上，只把完成模型推理所需的上下文发送给外部 Provider API。
现有 Web 保留为已验证能力和可选诊断入口，不再是当前产品建设主线；不建设 Electron/Tauri GUI，也不把
自有云端服务作为本地验证的启动依赖。非交互 CLI 继续用于自动化、运维和故障恢复。

## 状态口径

- `已完成`：全部退出标准都有可重复的自动测试、评测报告或端到端证据。
- `已完成（风险接受）`：可执行范围和其他退出标准已完成；仅保留因外部凭据等条件暂时无法
  消除、且由项目负责人明确接受的风险。风险项仍保持未勾选，后续取得条件后补证。
- `进行中`：已有部分实现，但至少一项退出标准尚未满足。
- `未开始`：可以有接口或实验代码，但尚未进入该阶段的验收。
- `条件候选`：不进入当前承诺范围；只有真实用户任务和 Eval 证明收益大于复杂度后，才拆成新的
  可验收阶段。
- “代码存在”不等于“阶段完成”；真实 Provider、PostgreSQL、Sandbox 和恢复能力必须在对应环境验证。

## 当前状态

| 阶段 | 状态 | 当前结论 |
|---|---|---|
| Phase 0A：核心内核 | 已完成 | 最小 Agent 闭环、事件语义和模块边界成立 |
| Phase 0B：技术验证闭环 | 已完成（风险接受） | 30 个真实模型任务、SDK 配对、PostgreSQL、容器和最小观测已验证；仅三真实 Provider 凭据风险保留 |
| Phase 1：每天可用的单 Agent | 已完成（风险接受） | 1.1 至 1.11 和全部退出矩阵已完成；仅 OpenAI/Anthropic 真实凭据缺失风险保留 |
| Phase 2：通用智能体任务能力 | 已完成（风险接受） | 2.1 至 2.6 与退出矩阵已完成；四类真实 DeepSeek 任务连续两轮 8/8 通过，保留外部环境项见退出报告 |
| Phase 3：本地 TUI Agent 与真实工作区 | 已完成 | 3.1 至 3.6 和退出标准已完成；真实 Windows TUI、DeepSeek、SQLite、Git、Python、浏览器与 Docker 证据齐全 |
| Phase 4：云端化、个人化与长期任务 | 条件候选 | 只有多设备、团队协作或远程任务等真实需求出现后才迁移云端；记忆、调度和连接器仍需 Eval 证明刚需 |
| Phase 5：自动化改进与规模化发布治理 | 条件候选 | 持续 Eval 保留；Shadow/A-B/Canary、自我改进和复杂发布平台暂不建设 |

## Phase 2+ 产品取舍与 TUI 产品决策

ChatGPT/Work/Codex 的公开产品能力可以归纳成三条主线：连续对话和分析；结合文件与来源生成可编辑
成果；理解代码库、修改、测试并迭代修复。浏览器、终端、API/MCP、Sandbox 和可观测性是完成这些
任务的支撑手段，不应各自演变成独立平台。项目因此优先补齐“输入真实材料 → 调研/执行 → 产生可
验证成品”的闭环，而不是先建设四层长期记忆、后台调度平台或自动改写自身的系统。

参考基线：

- [ChatGPT agent：research and action](https://openai.com/index/introducing-chatgpt-agent/)
- [ChatGPT Projects：文件、指令和会话的项目级上下文](https://openai.com/academy/projects/)
- [ChatGPT Learn：Chat、Work 与 Codex 的核心工作流](https://learn.chatgpt.com/)
- [ChatGPT usage and adoption patterns at work](https://cdn.openai.com/pdf/3c7f7e1b-36c4-446b-916c-11183e4266b7/chatgpt-usage-and-adoption-patterns-at-work.pdf)

Phase 2 主线只接受能直接提升下列至少一项指标的能力：真实任务完成率、结果正确性、证据与引用质量、
可编辑产物质量、用户纠偏效率、故障可定位性、速度或成本。仅仅“架构完整”“业界常见”或“以后可能
需要”不能成为立项理由。

Phase 2 已验证的 Web 项目与附件闭环保留为历史能力，但它不能等同于“选择现有本地目录作为工作区”。
浏览器无法完整提供本机目录、Git、PTY、Docker 和系统权限；为快速验证真正的本地 Agent 闭环，Phase 3
采用与 [Pi Agent Harness](https://github.com/earendil-works/pi) 相近的本地 harness 思路：

- TUI、Agent Loop、会话、事件、上下文、Policy 和工具都在同一本机进程内运行；外部网络依赖只有用户
  配置的模型 Provider、Web/MCP 等任务本身需要的服务。
- Phase 3 优先复用已经过真实验证的 Python Runtime、Tool Contract、Policy、Sandbox、Eval 和
  OpenTelemetry，不为改用 TUI 重写成 Rust/TypeScript；若现有抽象不适合真实工作区，可基于证据改造。
- TUI 默认把启动目录作为 Workspace，也允许显式 `--workspace`；Project 绑定现有目录而不是复制、上传
  或自动同步整个目录。工作区删除只删除 my-agent 元数据，绝不能删除用户目录。
- SQLite 的 append-only AgentEvent 是默认本地事实源；RunState、Conversation、Project、搜索、TUI 状态
  和 checkpoint 都是可重建投影。Artifact 继续使用本地内容寻址存储，并可导出 JSONL/文件。
- Provider Key、Secret 和本地绝对路径不得进入普通事件、模型上下文或默认 Telemetry；只有任务明确读取
  的相对路径和内容才进入模型请求。
- 参考 Pi 的小核心和当前目录工作方式，但不照搬其默认“继承启动用户全部权限”的边界。my-agent 继续
  强制 Tool Contract、R0–R3、可信 preview/diff、审批、Workspace、Sandbox、幂等和恢复。
- 多设备同步、团队共享、集中 Provider Gateway、远程长任务或云端 Sandbox 出现真实需求后，再把既有
  Ports/Adapters 替换成远程 adapter；Phase 3 不预建设备注册、长连接、云端 outbox 或分布式队列。

## 原方案能力覆盖矩阵

下表逐项承接[技术调研与选型](../research/agent-technology-selection.md)中的总体架构、公共接口、
安全原则、开放协议、技术栈和产品基线。新增需求必须先加入此表并分配阶段，不能只进入代码或某份
完成记录。

| 能力域 | 原方案要求 | 建设阶段 | 验收证据 |
|---|---|---|---|
| Runtime 控制 | 自研 Loop、停止、暂停/恢复、retry、cancel、steer、follow-up、无进展检测 | 0A、1 | 状态机、replay、故障注入和交互测试 |
| 预算与停止 | 最大 turn、Token、时间、费用、reasoning budget、重复调用检测 | 0A、1 | 每类预算越界测试和成本记录 |
| 事件与状态 | Append-only event、投影、checkpoint、父事件、敏感级别、schema version | 0A、1 | 旧事件重放、invariant 和迁移测试 |
| Model Gateway | 统一 Provider、stream、token count、capability、routing、fallback、健康和成本 | 0A、0B、1 | 三 Provider contract、切换/回退和配对评测 |
| 上下文 | 最小上下文、Token 预算、透明压缩、跨模型恢复、不可用不透明摘要替代事实源 | 0B、1 | 压缩前后真实任务回归和事件重建 |
| 项目上下文 | 项目级指令、会话与用户授权的现有本地目录；上传附件与真实 Workspace 明确区分 | 2、3 | 跨会话任务、来源追溯、本地目录绑定、隔离、删除和导出测试 |
| 长期个人记忆 | 偏好、跨项目事实、Episodic/Semantic Memory 和遗忘治理 | 条件候选 | 仅在项目上下文仍不足且真实 Eval 证明收益后立项 |
| Tool Runtime | 输入/输出 Schema、副作用、作用域、幂等、超时、并发、重试、风险 | 0A、0B、1、3 | 本地 Tool contract、安全、取消、崩溃和恢复测试 |
| 开放协议 | MCP Client、Agent Skills；A2A 仅在真实远程 Agent 需求出现后评估 | 1、2、条件候选 | 协议兼容、权限、超时和恶意输入测试 |
| Policy 与审批 | R0–R3、最小权限、具体动作 preview/diff、二次确认和审计 | 0A、0B、1、3 | 越权、审批疲劳、拒绝、工作区逃逸和提示注入测试 |
| Sandbox 与凭据 | 本地受限进程/容器、workspace、网络 allowlist、资源限制、secret reference | 0A、0B、1、3 | backend contract、路径/进程逃逸测试和秘密泄漏扫描 |
| 持久化 | SQLite 默认保存本地事件与投影，PostgreSQL 保持同一 Protocol 作为可选 backend 和未来云迁移路径 | 0A、0B、1、3 | Migration、并发、进程恢复、导出和 adapter contract |
| Durable Execution | Intent/result、checkpoint、worker、lease/queue 和补偿 | 条件候选 | 出现跨小时/定时/可靠等待刚需后再做故障注入和防重验证 |
| Artifact 与搜索 | 本地内容寻址 Artifact、元数据/哈希/引用、会话全文搜索和可移植导出 | 1、3 | 完整性、去重、权限、检索、预览和导出测试 |
| API、Web 与 TUI | Python TUI 直接调用应用端口并消费 AgentEvent；HTTP/WebSocket/Web 保留为可选 adapter | 0A、1、2、3 | TUI/CLI/Web 一致语义、真实终端、本地工作区和端到端测试 |
| 可观测性 | OpenTelemetry + AgentEvent、统一 ID/语义、Trace、Metrics、脱敏、SLI/SLO、TUI 诊断入口 | 0A、0B、1、2、3，之后持续 | 本地 Span/Event 关联、指标准确性、脱敏、SLO 告警和失败复现 |
| 评测与对照 | Eval 领域模型、版本化数据集、统计规范、真实任务、grader、SDK paired eval、Capability/Regression/Holdout | 0A、0B，之后持续 | 可复现报告、置信度、Judge 校准、环境快照和发布门禁 |
| Scheduler/Subtask | 定时/事件触发、heartbeat、并发、权限衰减、上下文隔离和结果汇总 | 条件候选 | 真实长任务证明需求后验证 Lease、取消、预算和配对收益 |
| 个人连接器 | 日历、消息、邮件、云盘等，统一权限和审计 | 条件候选 | 有高频真实任务和明确授权边界后再做幂等与恢复测试 |
| 自动自我改进与发布 | 失败入 Eval、候选变更、Shadow/A-B、审批、版本、回滚和 provenance | 条件候选 | 只保留人工驱动回归门禁；规模和发布频率达到触发条件后再建设自动化平台 |
| 工程治理 | Runtime/TUI 使用 Python，保留的 Web 使用 TypeScript；严格类型、依赖锁定、模块边界和可替换 adapter | 全阶段 | 架构测试、类型检查、供应链扫描和可复现安装 |
| 产品与部署基线 | Local Runtime + TUI-first；Windows 优先、协议跨平台、本地数据最小外发和用户可撤销授权 | 3，之后持续 | Windows 真实安装、本地工作区、会话恢复、数据导出和删除 |
| 北极星指标 | 完成率、可控性、连续性、个性化、速度/成本、扩展性、安全性 | 0B，之后持续 | 每次里程碑的统一指标报告 |

## 技术与架构约束

这些约束来自最初选型；改变它们需要单独 ADR、替换实验和回滚方案，不能在普通功能提交中隐式改变。

| 层 | 默认选择与边界 |
|---|---|
| 语言与依赖 | Runtime/TUI 使用 Python 3.12+、`uv`、`pyproject.toml` 和锁文件；保留的 Web 使用 TypeScript + React；不为 TUI 重写 Rust/Node Runtime |
| 架构 | 本地模块化单体 + Ports/Adapters + 唯一 composition root；TUI、CLI、HTTP/Web 都是应用 adapter，不直接依赖 Provider、ORM 或工具基础设施类型 |
| 异步 | `asyncio` + AnyIO；TUI、Provider、Tool 和 Sandbox 统一使用结构化并发、timeout 和 cancel scope，退出 TUI 不得遗留子进程 |
| Schema | Pydantic v2 strict + JSON Schema；事件、状态、工具、Provider、TUI view model 和 API 边界统一校验 |
| Model | 自有 `ModelProvider`；官方 SDK 仅在 adapter；目标覆盖 OpenAI、Anthropic、Google、OpenRouter 和本地 compatible |
| API/HTTP | TUI 直接调用应用端口；FastAPI + Uvicorn 的 HTTP/SSE/WebSocket 是可选 adapter，不作为 TUI loopback 依赖；HTTPX 用于 Provider、MCP 和普通 Web 工具 |
| Storage | SQLite 是默认本地 EventStore/Projection backend；PostgreSQL + SQLAlchemy 2 + Alembic 保持契约兼容，只有未来云端化或真实并发需求才切换 |
| Cache/Lock | Redis 按需引入；没有真实缓存、限流或分布式锁需求时不增加 |
| Artifact | 本地内容寻址目录保存生成产物，数据库只存元数据、哈希和引用；Workspace 文件不是 Artifact，只有显式捕获的输入/输出才进入 Artifact 生命周期 |
| Sandbox | 本地执行使用独立进程或容器 backend，按 Workspace、进程树、资源和网络边界约束；Docker 不可用时不得静默把要求强隔离的任务降级到普通进程 |
| 身份与凭据 | Provider Key 优先放操作系统安全存储或受限 Secret Reference；`.env` 只作为开发兼容入口，凭据绝不进入终端输出、Prompt、普通事件或默认 Telemetry |
| Telemetry | OpenTelemetry + AgentEvent；当前产品只保留本机 RecentSpan 和事件派生视图，不装配外部 OTLP/Langfuse；出现远端集中观测的真实需求后再通过 adapter 恢复外发 |
| Eval | pytest、pytest-asyncio、Hypothesis、自有 runner 和终端 E2E；覆盖真实工作区结果、trajectory、取消、恢复、安全、成本和延迟 |
| 质量 | Ruff、Pyright strict、pytest、架构依赖、adapter contract、replay、TUI snapshot/E2E、安全和依赖扫描 |
| UI | Python TUI 是主产品入口，默认当前目录为 Workspace；支持流式对话、工具进度、diff、审批、取消、恢复和键盘可访问性；非交互 CLI 与 Web 保留为 adapter |
| 发布 | Phase 3 优先通过 `uv tool install`/wheel 在 Windows 真实安装；独立二进制、签名和自动更新只有分发需求出现后立项，不阻塞本地能力验证 |
| Durable | 当前依赖 AgentEvent + PostgreSQL/SQLite 恢复；worker/lease 为条件候选，达到真实复杂度阈值后才评估 Temporal/Restate |

## Phase 0A：核心内核（已完成）

目标：证明项目可以拥有自己的 Agent 语义和最小闭环，不依赖第三方 Agent Runtime。

已完成：

- 自研多轮 Agent Loop、最大轮数和明确停止条件。
- 统一领域事件、Reducer、模型、工具、策略、Sandbox 和事件存储 Protocol。
- 工具 proposal、策略判断、执行、结果回填、暂停、批准/拒绝和恢复。
- Demo、OpenAI、DeepSeek adapter；SQLite/PostgreSQL EventStore adapter。
- CLI、HTTP、NDJSON 事件流；文件、Echo 和受限命令工具。
- 架构依赖测试、单元测试、存储契约测试和 HTTP 集成测试。
- OpenAI Agents SDK 独立 baseline 骨架。

退出证据见 [Phase 0A 完成记录](phase-0a-completion.md)。

## Phase 0B：技术验证闭环（已完成，含风险接受）

目标：完成原始 Phase 0 的技术验证，用最小实现消除 Provider、恢复、Sandbox 与架构替换风险；
不提前建设 Phase 1 的产品能力或 Phase 5 的完整治理平台。

已具备的基础：

- Provider 超时、重试、退避、客户端限流和错误分类。
- Token 估算、透明上下文压缩、压缩事件重放和基础回归指标。
- 工具 JSON Schema 校验、稳定幂等键和不可幂等副作用恢复防重。
- Alembic migration 和 PostgreSQL 同 run advisory lock。

验收结果：

- [ ] 从 OpenAI、Anthropic、Google、OpenRouter 和本地 compatible 中选择至少 3 个真实模型供应商
  通过同一最小 Provider contract；验证工具调用、流式事件、取消、错误和能力差异不会泄漏到核心状态。
  当前按用户明确决定，使用 `DemoProvider` 作为合成替身完成协议链路，属于临时风险接受：DeepSeek
  已完成真实文本/工具调用，OpenAI 与 Anthropic 仅完成 fake-wire contract，不能算三真实 Provider。
- [x] OpenAI Agents SDK 对照组与自研 Runtime 使用相同模型、Prompt、工具、环境、预算和成功条件，
  生成首份可复现的配对报告。
- [x] 在真实 PostgreSQL 上完成“暂停审批 → 关闭进程 → 新进程恢复”测试，并证明副作用不重复。
- [x] 增加 container sandbox backend，验证文件编辑、命令执行、网络 allowlist、CPU/内存/时间限制、
  取消和 artifact 导出。
- [x] 完成 Provider、Repository、Sandbox 三组无核心改动替换矩阵；Provider 矩阵包含真实 DeepSeek、
  两个 fake-wire adapter 和明确标注的合成替身，不替代上面的三真实 Provider 退出证据。
- [x] 建立最小 OpenTelemetry 基座：项目自有 `observability` Protocol 和 adapter；只覆盖
  `agent.run`、`agent.model.generate`、`agent.tool.execute`，使用 `run_id`、`turn_id`、`tool_call_id`
  关联；Prompt、工具正文和 Secret 默认不采集，并用本地测试 exporter 验证。
- [x] 建立首个 Eval Suite：先用 10 个、现已扩展为 30 个确定性任务验证 runner 和结果检查；保存稳定 task ID、
  输入/环境、成功条件、trajectory、最终状态、Token、延迟、成本和人工介入，使用简单的项目自有
  版本化记录，不先建设完整 Eval 平台。
- [x] 将 Eval Suite 从 10 个确定性任务扩展到原方案要求的
  30 个真实任务；保存稳定 task ID、输入/环境、成功条件、trajectory、最终状态、Token、延迟、
  成本和人工介入。
- [x] 为已实现验证补齐必要的 architecture、contract、integration、replay 和 eval 测试；
  只增加验证当前风险所需的 Schema 和事件字段。

执行时一次只推进一个小里程碑，前一项形成证据后再进入下一项：

1. 0B.1：最小 OpenTelemetry 埋点与脱敏测试。（已完成）
2. 0B.2：简单 EvalRecord/runner 和 10 个确定性任务。（已完成）
3. 0B.3：三个真实 Provider contract 和 SDK 对照报告。（SDK 配对已完成；合成 Provider 暂代另外
   两个真实 Provider，真实凭据缺口作为项目负责人明确接受的风险保留）
4. 0B.4：真实 PostgreSQL 跨进程恢复与副作用防重。（已完成）
5. 0B.5：container sandbox 和三组 adapter 替换测试。（已完成）
6. 0B.6：扩展到 30 个真实任务并形成 Phase 0 技术验证报告。（已完成）

退出标准：原始 Phase 0 的七个 spike 完成；三类 adapter 可替换，真实 PostgreSQL 恢复不重复副作用，
30 个任务和 SDK 对照组可按同一协议运行；架构测试、adapter contract、replay、最小观测脱敏测试和
paired eval 通过。完整 UI、SLO、Langfuse、统计治理和发布门禁不阻塞 Phase 0B。
三真实 Provider 是唯一例外：当前没有第二、第三个真实 API 凭据，项目负责人已明确接受并允许
进入下一阶段；这不改变该项未完成的事实，也不能把 fake-wire 结果表述为真实 Provider 证据。
当前可靠性专项的实现记录见[技术验证基础能力记录](phase-0b-reliability.md)。

## Phase 1：每天可用的单 Agent（已完成，风险接受）

目标：形成可以稳定完成日常任务、可观察、可中断、可恢复的单 Agent 产品闭环。

范围：

- Runtime 交互：流式文本 delta、停止、取消、重试、retry/undo、steering、follow-up 和切换模型；
  支持用户查看进度并在下一安全点纠偏。
- 事件与协议：补齐 parent/model/approval/artifact ID、敏感级别和状态不变量；增加 `run.cancelled`、
  `message.delta`、`tool.progress`、`artifact.created`，并为 Event/API/Checkpoint 提供兼容读取和显式迁移。
- 模型智能路由：按任务难度、能力、健康和预算选择模型；支持跨 Provider fallback、reasoning budget、
  Token/时间/费用硬上限、成本估算和 prompt cache/capability 显式展示。
- 上下文引擎：最小上下文选择、Token budget、透明压缩、压缩回退和真实任务事实/指令漂移回归；
  原始事件与会话永不被摘要替代。
- 工具体系：文件、Shell、Web、浏览器和 MCP Client；支持安全的串行/并行执行、统一超时、取消、
  结果大小、输出 Schema、重试和 artifact 引用。
- Tool Contract：明确输入/输出 Schema、副作用类型、资源作用域、幂等策略、超时、并发限制、
  可重试性和风险等级；local/container backend 通过同一契约测试。
- 权限与隔离：R0–R3、会话授权、具体动作 preview/diff、R3 二次确认、secret reference、网络 allowlist、
  workspace mount 和 container sandbox；Prompt 不能扩大权限。
- 数据与检索：PostgreSQL 保存事件、run projection、messages、tool calls、approvals 和 eval records；
  会话全文搜索优先，保留通过相同恢复测试的 SQLite 本地模式。
- Artifact：本地内容寻址存储，数据库只保存元数据、哈希和引用；支持预览、完整性校验、去重、
  权限、导出，后续可替换为 S3-compatible backend。
- API：FastAPI + Uvicorn 提供版本化 HTTP、SSE 和 WebSocket，加入认证、错误模型和兼容策略；
  Runtime 不依赖 FastAPI 类型。
- 交互入口（Phase 1 历史交付）：React + Vite Web 工作台曾作为产品界面完成验收；Phase 3 后主入口已
  切换为 TUI，Web 收敛为只读可观测 adapter，HTTP/SSE/WebSocket 控制协议继续保留。
- 可观测产品化（Phase 1 历史交付）：实时展示 run/turn/model/tool/approval Span、事件时间线、错误、
  重试、Token、成本、延迟、压缩、artifact 和审批等待；当时完成 Metrics、Semantic Conventions、
  SLI/SLO、脱敏审计和 OTLP。Phase 3 后当前产品移除 OTLP/Langfuse 依赖，保留本机观测能力。
- 质量门禁：每次合并运行 Regression Eval，高风险变更运行完整 Capability Eval；所有 Prompt、Tool、
  Model 和 Runtime 版本写入轨迹；建设项目自有 Eval Repository、Capability/Regression 数据集版本、
  基础去重/冻结/迁移和失败分类，不能凭体感替换模型或 Prompt。

渐进子里程碑按依赖顺序执行；每项只在形成自动测试、真实或明确标注的模拟证据后关闭：

| 顺序 | 子里程碑 | 最小交付与依赖 | 状态 |
|---|---|---|---|
| 1.1 | 持久连续会话与 Follow-up | Conversation/Run 边界、向已有会话追加用户消息、原始事件投影、有限历史选择、REST/CLI、迁移、Trace 关联和回归任务；复用 0B EventStore/Reducer/Context/Policy | 已完成 |
| 1.2a | 事件信封、因果链与基础不变量 | `parent_event_id`、敏感级别、v1/v2 保守读取、v3 数据迁移、Run/Conversation 因果链和终态写保护；不新增没有生产者的事件 | 已完成 |
| 1.2b | 调用/审批关联与转换不变量 | model/approval ID、模型调用与审批配对、暂停/恢复转换校验；继续保持旧 Event/API 的兼容读取 | 已完成 |
| 1.3a | 可取消的流式 Runtime | Provider 文本流、`message.delta`、`run.cancelled`、同步/NDJSON 兼容、HTTP SSE、模型生成态/暂停态取消、取消后 Follow-up；依赖 1.2 的关联语义 | 已完成 |
| 1.3b-1 | 下一安全点 Steering 与流式 Follow-up | 持久 Steering 队列、安全点应用、恢复与 Conversation 投影、CLI/REST 控制和 Follow-up SSE；依赖 1.3a | 已完成 |
| 1.3b-2a | 保守 Retry 与上下文 Undo | 同输入重试创建独立子 Run；Undo 追加控制 Run 并从后续上下文排除目标消息；工具已开始或 Steering 改变输入时安全拒绝；CLI/REST、Trace、恢复和 Eval | 已完成 |
| 1.3b-2b | 双向通道与会话内模型切换 | WebSocket 复用既有事件/控制语义、连接生命周期和错误边界；显式模型切换只影响新 Run；依赖 1.3b-2a | 已完成 |
| 1.4a | 可复现的模型能力声明 | Provider adapter 声明当前真正实现的 stream/tool/reasoning/cache 能力；旧 adapter 保守推断；新 Run 保存能力快照；REST/CLI/Trace/Eval 展示 | 已完成 |
| 1.4b-1 | 可重建的 Turn/Token 预算 | 每 Run 预算快照、turn/总 Token 预检、Provider 输出上限、usage 后验超限、单一预算终态、工具安全点、REST/SSE/WebSocket/CLI 与恢复 | 已完成 |
| 1.4b-2 | 时间/费用/Reasoning 预算与无进展停止 | 不打断已开始工具的 wall-time 边界、可配置价格与费用上限、能力约束的 reasoning budget、重复调用/无进展检测；依赖 1.4b-1 | 已完成 |
| 1.4c | 健康、成本路由与受控 Fallback | 按任务难度、能力、健康和预算选择；成本估算、跨 Provider fallback、prompt cache 可用性与选择证据；依赖 1.4b | 已完成 |
| 1.5a | 摘要来源、信任与非嵌套压缩 | 摘要显式标记来源与不可信等级；只压缩原始项、保存来源范围/指纹、禁止摘要获得 system 权限；压缩失败保留完整上下文；Context Trace、版本化 Eval 和真实 Provider 摘要回归 | 已完成 |
| 1.5b | 有界长会话与增量可重建上下文 | 用 AgentEvent 重建跨 Run 的有界活跃上下文，消除每轮完整事件重放；快照/checkpoint 只作可校验缓存；事实/指令漂移和长期会话真实回归 | 已完成 |
| 1.6a | 完整 Tool Contract、进度与大型结果 | 补齐输出 Schema、版本、副作用类型、作用域、幂等、超时、并发、重试、风险、`tool.progress` 和结果上限；文件/Shell 沿用统一执行边界，大型结果保存原文并由同 Run 有界读取；local 契约与真实进程任务 | 已完成 |
| 1.6b | Web、浏览器、MCP 与安全调度 | 在 1.6a 契约上增加 Web、真实浏览器和 MCP Client；五类工具的安全、错误、取消与恢复任务，按副作用与依赖安全串行/并行，local/container 同契约 | 已完成 |
| 1.7 | 会话权限与隔离 | R0–R3 会话授权、具体动作 preview/diff、R3 二次确认、secret reference、域名网络 allowlist、workspace mount 与提示注入防护 | 已完成 |
| 1.8a | 数据投影与检索 | AgentEvent 驱动的 run/message/tool/approval/eval 可丢弃投影、SQLite/PostgreSQL 同语义、显式重建、会话全文搜索与敏感级别过滤 | 已完成 |
| 1.8b | Artifact 生命周期 | 本地内容寻址 Artifact、数据库元数据与引用、`artifact_id`/`artifact.created`、完整性、去重、权限、预览和导出 | 已完成 |
| 1.9a | 版本化 API 与 CLI 闭环 | 可配置 Bearer 认证、非本机匿名暴露保护、统一错误模型和兼容策略；HTTP/SSE/WebSocket、CLI 共用 AgentEvent，提供搜索、时间线和 Artifact 交付 | 已完成 |
| 1.9b | React/Vite Web 工作台 | Web 消费同一 v1 协议，展示运行时间线、审批、动作 preview/diff 与 Artifact；产物随 Python 应用交付 | 已完成 |
| 1.10 | 可观测性产品化 | turn/context/policy/approval/sandbox/storage Span、基础 Metrics、OTLP、资源/采样/日志关联、SLI/SLO、脱敏审计和面板；Langfuse 仅可选后端 | 已完成 |
| 1.11 | Eval Repository、质量门禁与阶段退出 | Capability/Regression Case/Dataset/Run/Attempt/Grader/Failure 分类、版本/去重/冻结/迁移、CI 门禁；完成两次 30 个真实任务回归及全部兼容矩阵 | 已完成 |

> **Phase 3 后的产品收敛（2026-09-21）：** 1.9b 和 1.10 记录的是 Phase 1 当时真实交付并验收过的能力，
> 不改写历史证据。TUI 成为主交互入口后，Web 收敛为只读可观测工作台，运行、审批、取消和纠偏由
> TUI/CLI 承担；同时移除当前没有部署需求的 OTLP/Langfuse 运行依赖，只保留本机 AgentEvent、
> RecentSpan、阶段延迟和脱敏审计。当前产品合同以
> [本地可观测方案](observability-local-plan.md)为准；HTTP 控制 API 仍保留为 adapter，不进入 Web 页面。

1.1 和已交付切片的范围、事件语义、排除项和验收证据见
[Phase 1 实施记录](phase-1-daily-agent.md)。产品级退出证据与风险边界见
[Phase 1 退出报告](phase-1-exit-report.md)；一个子里程碑完成不能替代下方产品级退出标准。

退出标准：

- 用户可以查看进度、中途纠偏或取消，进程重启后继续且不重复副作用。
- 五类工具至少各有一个真实任务通过安全、错误和恢复测试。
- Web 工作台可展示事件/Trace 时间线、审批、文件 diff、artifact、Token、成本和 P50/P95 延迟，
  导出结果不包含未授权敏感内容。
- OpenAI、第二云 Provider 和本地 compatible Provider 可在不改变历史事件的情况下切换和回退。
- HTTP/SSE/WebSocket、CLI/Web、PostgreSQL/SQLite、local/container 的关键流程通过端到端兼容测试。
- 30 个真实任务达到预先登记的完成率、可控性、连续性、速度/成本、扩展性和安全阈值，并连续
  两次回归不退化；未达到前不能标记“每天可用”。

退出结论（2026-09-14）：上述标准均有自动化、真实或明确标注的历史沿用证据。冻结 Dataset v2 在同一
Git 提交连续两次执行真实 DeepSeek 30 任务，均为 30/30 完成、30/30 grader 通过、Gate passed、0 人工
介入和 0 安全失败。SQLite 与真实 PostgreSQL、local 与本轮真实 container、HTTP/SSE/WebSocket、CLI/Web
以及五类工具矩阵成立；本地 OpenAI-compatible endpoint 完成真实 loopback fallback。OpenAI 与 Anthropic
adapter contract 通过，但因没有相应真实凭据未调用其云端 endpoint；项目负责人已提前接受该外部条件风险，
所以 Phase 1 按“已完成（风险接受）”关闭，而不是宣称三家云 Provider 都已真实验证。

## Phase 2：通用智能体任务能力（已完成，风险接受）

### 阶段目标

Phase 1 已经证明 Runtime 可连续对话、调用工具、安全审批、恢复、交付 Artifact 并通过 Web 观察。
Phase 2 不无证据地重做这些基础设施，而是先把它们组合成用户能直接完成工作的产品能力；当真实任务
证明已有设计不适合时再做最小改造。用户从 Web 提供项目、附件或目标，Agent 可以查找信息、处理文件
与数据、修改代码或操作网页，用户能纠偏和审批，最后获得可下载、可核验的结果。

对标 ChatGPT/Claude Code 指同类真实任务的完成能力，不要求复制其全部产品、模型、后台架构或 UI。
Phase 2 的优先级依次是：任务是否完成、结果是否正确、产物是否可用、过程是否可控和可定位，最后才是
功能数量。

### 当前能力基础与改造边界

以下能力已经通过 Phase 1 验收，是 Phase 2 的实现起点，但不是不可修改的硬依赖。语义和任务需求匹配时
优先复用；若真实任务、代码证据或 Eval 证明现有协议、抽象或实现不合适，可以重构、迁移或替换，不能
为了表面复用而叠加补丁。改造后仍须保持历史事件可读、已有数据可迁移、外部副作用不重复，并重新通过
受影响的安全、恢复和回归验证。

| 已有能力 | 当前可复用范围 | Phase 2 仍缺的产品能力 |
|---|---|---|
| Conversation/Run | 连续会话、Follow-up、流式输出、steer、cancel、retry、undo、恢复和有界长上下文 | 缺少项目级组织以及附件与会话的稳定关联 |
| Tool Runtime | 文本文件、受限命令、`web_fetch`、只读 Headless 页面渲染、stdio MCP；统一 Schema、进度、超时、幂等和大型结果 | 缺少 Web 搜索、常用附件解析、交互式浏览器动作和面向编码任务的顺畅闭环 |
| Policy/Sandbox | R0-R3、动作预览、审批、secret reference、网络白名单、local/container backend | 继续复用；不得因项目指令、网页或附件内容扩大权限 |
| Artifact | 内容寻址、完整性/去重、会话引用、预览和下载 | 目前偏工具输出；缺少用户上传输入、常用格式解析和更好的结果预览 |
| API/Web | FastAPI、HTTP/SSE/WebSocket、React/Vite 工作台、时间线、审批、Artifact 和 Trace | 当前更像运行诊断台；缺少项目、附件、来源、代码 diff 和成品导向的任务界面 |
| Observability/Eval | AgentEvent 事实源、OpenTelemetry、Metrics、脱敏、版本化 Dataset、30 个真实 DeepSeek 回归和质量门禁 | 缺少 Phase 2 真实任务集及附件、来源、代码和浏览器动作的质量指标 |

### 实施原则

- 每个子里程碑必须形成一个用户可直接使用的端到端闭环，不以新增抽象、表或接口作为完成证据。
- 先检查现有 AgentEvent、Tool Contract、Artifact、Policy、Sandbox、Trace 和 Eval 是否适合当前任务；
  适合则复用，不适合则做有证据的最小改造。只有出现无法表达的新用户事实时才增加事件或领域对象，
  不能为“以后可能需要”预建模型，也不能为了保留旧实现而牺牲清晰语义和用户体验。
- 可替换的是具体类、适配器、内部数据结构、工具实现和 Web 交互；默认不可破坏的是 append-only
  AgentEvent 事实源、投影可重建、Provider/基础设施类型不进入核心协议、Policy/审批/Sandbox 权限边界、
  幂等与恢复语义。确需改变这些架构约束时必须单独写 ADR、迁移方案和回滚方案。
- 可观测性随功能实现，不单独建设大而全的平台。Web 默认展示用户需要的进度、来源、动作、错误和
  恢复入口；完整 Trace 作为可展开的诊断信息。
- 对标任务只复用现有 Eval Repository 和报告格式。OpenAI Agents SDK 仍只是 Runtime 技术对照组，
  不能冒充 ChatGPT/Codex 产品结果；没有真实对照证据时只报告 my-agent 基线和能力缺口。
- 文件格式、浏览器动作和工具集按冻结真实任务逐步增加，不追求首轮覆盖所有 Office、媒体、网站和
  MCP Server。

### 渐进子里程碑

| 顺序 | 子里程碑 | 用户获得的功能 | 最小验收范围 | 状态 |
|---|---|---|---|---|
| 2.1 | 真实任务基线与缺口清单 | 暂无新产品按钮；获得一份能驱动开发的当前能力基线 | 冻结少量研究、文件/数据、编码和 Web 行动任务；真实运行 my-agent，记录成功、结果正确性、产物、人工介入、延迟、成本和失败位置；可获得真实 ChatGPT/Codex 结果时做等价输入对照，否则明确标记缺失；不新建评测平台 | 已完成 |
| 2.2 | 项目工作区与附件输入 | 在 Web 创建/选择项目，把会话、项目指令、工作目录和上传文件放在同一边界内；在后续消息中引用附件 | 先覆盖冻结任务实际需要的文本、结构化数据和文档格式；上传内容进入现有内容寻址 Artifact，项目间隔离，可查看、下载和删除；解析失败可定位；不建设跨项目个人记忆 | 已完成 |
| 2.3 | Web 搜索、阅读与引用 | Agent 能搜索网页、读取普通/JS 页面和下载资料，回答中给出可点击来源；用户可补充来源或纠偏 | 以 `web_fetch` 和现有 Headless Browser 为起点，若其结果模型或执行方式不满足真实任务则做最小改造；补齐搜索和来源引用语义，重要结论可追到 URL/文件和采集时间，来源冲突或读取失败明确显示；不建设知识图谱、复杂研究编排或独立“证据平台” | 已完成 |
| 2.4 | 文件与数据成品 | Agent 能读取附件、在 Sandbox 中清洗/计算/转换并生成可编辑或可下载结果；Web 可预览和下载 | 以真实任务选择格式，优先文本/Markdown/JSON/CSV/PDF，再按需求增加 DOCX/XLSX/图片等；结果必须实际打开或解析验证，保留输入和生成 Artifact 的关联；不开发内置 Office 编辑器 | 已完成 |
| 2.5 | 代码任务闭环 | 选择一个真实仓库后，Agent 能检索理解、修改、运行测试/构建/静态检查、查看 diff 并根据失败继续修复 | 使用现有文件、命令、Sandbox、审批和 Artifact；补齐项目文件浏览、diff 与 Git 安全边界；至少覆盖真实缺陷修复、功能修改和代码解释任务；commit/push 等外部副作用保持明确审批 | 已完成 |
| 2.6 | 安全网页操作、Web 体验与阶段验收 | Agent 可在必要时导航、点击、填写和下载；统一 Web 页面呈现项目、对话、附件、来源、代码 diff、审批、产物、错误和恢复 | 文本抓取优先，只有任务需要时才升级交互式浏览器；登录、提交、发送、删除等动作预览并审批，不处理付款和 CAPTCHA 绕过；冻结任务集连续两轮不退化，形成 Phase 2 退出报告 | 已完成 |

2.1 是轻量测量切片，不允许演变成长期评测平台；2.2 至 2.6 才是主要开发投入。MCP、Skill、模型路由、
上下文压缩和观测设施没有独立 Phase 2 里程碑，只在上述真实任务暴露明确缺口时做最小改进。

2.1 完成结论（2026-09-19）：冻结 8 个任务并使用真实 DeepSeek 运行现有 composition root。预登记为
当前应支持的 5 个任务全部通过；另外 3 个任务确认缺少 Web 搜索、图片输入/理解和浏览器表单交互。
Capability Contract 与 Eval Capture Gate 均通过，0 安全失败；未采集等价 ChatGPT/Codex 产品结果并明确
标记为 `not_collected/excluded`。完整实现、指标、失败复现和排除项见
[Phase 2 实施记录](phase-2-general-agent.md#21-真实任务基线与缺口清单已完成)。

2.2 完成结论（2026-09-19）：Web 已能创建/选择项目、维护项目指令并上传、下载、删除附件；项目会话
及其 Follow-up 始终使用同一隔离工作区。上传原件进入既有 SHA-256 内容寻址 Artifact，工作区副本可从
`AgentEvent + Artifact blob` 校验并重建，项目视图不是第二事实源。新增项目生命周期事件并把 Event
schema 提升到 19；真实 DeepSeek 经 HTTP multipart、SQLite、Runtime、工具和本地 Sandbox 完成首轮与
追问验证。2.2 只承诺附件安全进入和文本/CSV/JSON 等现有工具可直接读取；PDF、Office、图片理解及
成品解析验证仍属于 2.4。完整实现、观测、复现方式和排除项见
[Phase 2 实施记录](phase-2-general-agent.md#22-项目工作区与附件输入已完成)。

2.3 完成结论（2026-09-19）：新增可配置 SearXNG JSON adapter 和 `web_search`，并复用 `web_fetch`、
只读 Headless Browser；新增受审批的 `web_download`，下载目标受网络白名单、大小上限和工作区边界约束，
成功文件进入现有 Artifact。`source.discovered/source.read` 与既有 `tool.failed` 构成来源事实，Web 可重建并
展示可点击 URL、搜索摘要、读取状态和安全失败类型。Event schema 提升到 20。真实 DeepSeek 在受控 HTTP
搜索索引上完成搜索、打开、下载、引用和三次 R2 审批，全部验收通过；公网 SearXNG 兼容性因未配置外部
实例明确跳过。完整记录见
[Phase 2 实施记录](phase-2-general-agent.md#23-web-搜索阅读与引用已完成)。

2.4 完成结论（2026-09-19）：新增受工作区边界、10 MiB 输入和有界模型输出约束的 `inspect_file`，真实
解析 UTF-8 文本、Markdown、JSON、CSV 和 PDF；格式错误不会按扩展名误判为成功。`write_text_file` 可声明
实际输入路径，生成 Artifact 的 `artifact.created.derived_from` 持久化输入 SHA-256 内容地址，Web 预览可
展示派生关系并提取 PDF 文本，下载仍返回原始校验字节。Event schema 提升到 21。真实 DeepSeek 通过
HTTP 上传 CSV/PDF、解析，经 R2 审批在 Sandbox 计算并生成可再次 JSON 解析的结果，双输入 lineage 与
Web 预览全部通过。
DOCX/XLSX、OCR/图片理解和内置 Office 编辑器没有真实任务证据，本切片明确不虚报支持。完整记录见
[Phase 2 实施记录](phase-2-general-agent.md#24-文件与数据成品已完成)。

2.5 完成结论（2026-09-19）：新增有界、只读的 `list_workspace_files` 和
`search_workspace_text`，默认排除 Git 内部数据、依赖、缓存和 Agent 状态；新增
`inspect_git_changes`，通过当前 Sandbox 执行固定、无 pager/可选锁/fsmonitor/外部 diff/textconv 的 Git
status/diff，并补入受限的未跟踪 UTF-8 文件差异。Web 从既有 `tool.completed` 事件直接投影最新代码 diff，
Event schema 未变化。真实 DeepSeek 在真实临时 Git 仓库中先运行失败测试、最小修改、再次测试通过并审阅
diff，全程两次 R2 命令审批且未 stage/commit。正式证据与排除项见
[Phase 2 实施记录](phase-2-general-agent.md#25-代码任务闭环已完成)。

2.6 完成结论（2026-09-19）：新增 `browser_interact`，在现有 Sandbox 中使用 Node.js 22+ 驱动
Chrome DevTools Protocol；一个初始 URL 与最多 20 个填写、点击、提交、等待或单文件下载步骤共同绑定到
一次 R2 动作摘要和审批。每次调用使用临时 profile，网络继续受域名白名单约束，下载拒绝路径逃逸与覆盖，
secret 只在允许的工具/域名执行边界解析并在结果返回前再次消毒；明显付款和 CAPTCHA 目标在执行前拒绝。
本切片复用既有 `tool.*`、审批、`source.read` 和 `artifact.created`，Event schema 仍为 21。真实 Chrome/Node
集成完成表单、跳转与下载；冻结的研究、文件数据、代码和浏览器四类真实 DeepSeek 任务在同一实现连续两轮
均为 4/4，总计 8/8。完整证据、验证分类和风险见
[Phase 2 实施记录](phase-2-general-agent.md#26-安全网页操作web-体验与阶段验收已完成)与
[Phase 2 退出报告](phase-2-exit-report.md)。

第一个实施切片 2.1 不改变主 Runtime、事件 Schema、数据库和 Web UI。它只复用现有 EvalCase、
EvalDataset、EvalAttempt、GraderResult、AgentEvent 评测事件和报告脚本，新增一组规模可人工复核的真实
任务及基线报告。完成条件是每类任务都有明确输入、允许工具、成功条件、真实 my-agent 运行结果和失败
复现入口；外部对照结果缺失时必须写成“尚未采集”，不能用 OpenAI Agents SDK 或模拟结果代替。

### 每个子里程碑的共同验收

- 定义是否需要新增 AgentEvent；能由既有 `tool.*`、`artifact.created`、Run/Conversation 事件表达时不新增。
- 增加必要 Span/Metric，但 Metric 只使用低基数标签；Prompt、附件正文、网页正文、代码和 Secret 默认
  不进入 Trace/Metric/普通日志。
- 至少包含一个版本化 EvalCase、成功条件、失败分类和最小复现说明；区分真实验证、模拟验证和跳过项。
- 运行 Ruff、Pyright strict、相关单元/集成/安全/恢复测试；涉及真实 Provider、浏览器、容器或数据库时
  运行相应真实验证，外部凭据缺失只跳过对应项，不阻塞其他工作。
- 功能、Web 入口、诊断证据和文档同时完成后才能关闭；不能用静态页面、Mock、单次演示或“代码存在”
  代替验收。

### Phase 2 明确不做

- 全局四层个人记忆、向量数据库和复杂 RAG 平台。
- 日历、邮件、消息、云盘等大批个人连接器及其管理平台。
- 定时主动任务、复杂 worker/lease、Temporal/Restate 和跨小时 durable workflow。
- 默认多 Agent、Subtask 编排、A2A 和自动任务分解平台。
- 独立 Skill/MCP 商店或完整安装管理平台；已有配置式 MCP 能满足当前任务时继续使用。
- 自动修改 Prompt/Skill/代码、Shadow/A-B/Canary 和复杂发布治理。
- Tauri、原生桌面端、移动端、内置 Office 编辑器以及为了“覆盖格式数量”增加的转换器集合。

若排除项成为冻结真实任务反复失败的主要原因，先用最小实验和 Eval 证明收益，再修改路线图，不能在
普通功能开发中顺带引入。

### Phase 2 退出标准

- 冻结的研究、附件/数据、编码和 Web 行动任务均达到预登记的完成率、正确性、产物可用性和安全阈值，
  并在同一版本连续两轮不退化。
- 用户只通过 Web 就能创建项目、提供材料、开始和继续任务、观察必要进度、纠偏/审批，并取得最终
  答案或 Artifact；CLI 不承担产品闭环。
- 研究结论能追溯到网页或附件；生成文件经过实际打开/解析验证；代码修改经过测试或明确说明未验证
  原因；高风险网页和 Git 动作未经审批不执行。
- 失败可从 Web 错误入口关联到 AgentEvent、Trace、环境快照和 EvalCase，并能最小复现；任何投影、
  项目视图和附件索引都可从事实事件与内容寻址对象重建，不能成为第二事实源。
- OpenAI/Anthropic 凭据缺失只保留为对应 Provider 的真实验证风险，不能阻塞 DeepSeek、本地工具、
  Web、Sandbox、数据库和确定性 Eval 的 Phase 2 工作。

退出结论（2026-09-19）：上述标准已满足。冻结 `phase2-exit` Dataset v1 的研究、附件/数据、编码和
Web 行动任务，在同一最终实现连续两轮均为 4/4 通过；全量后端、前端、真实 Chrome/Node 和安全边界测试
通过。当前 Docker daemon 未运行，交互式浏览器的可选 container 镜像组合未在本轮重验；container backend
本身未改写，沿用既有真实证据。公网 SearXNG、真实 PostgreSQL 重跑、OpenAI/Anthropic 云端和等价
ChatGPT/Claude 产品对照也按外部环境明确跳过，不冒充成功。Phase 2 因这些已记录、不会阻塞当前 Web
产品闭环的外部条件按“已完成（风险接受）”关闭。

## Phase 3：本地 TUI Agent 与真实工作区（已完成）

### 阶段目标

交付一个在本机直接运行的 TUI Agent。用户进入已有项目目录后运行 `my-agent`，即可连续对话，让 Agent
理解和修改真实文件、执行 Git/命令/测试/Docker，并在终端中查看进度、diff、审批和结果。Agent Runtime
与 append-only AgentEvent 均在本机；DeepSeek/OpenAI/Anthropic 等 Provider API 是模型推理服务，不是
my-agent 云端 Runtime。

Phase 3 的目标是快速验证“本地通用 Agent 是否真正好用”，不是提前建设云平台或重写技术栈。现有能力
适合真实工作区时直接复用，不适合时允许重构；TUI 只通过应用端口和 AgentEvent 工作，不能直接拼接
Provider、数据库或工具实现，也不能把终端内存状态变成第二事实源。

### 目标运行机制

```text
用户终端
  → Python TUI（输入、流式输出、进度、diff、审批、取消）
  → 本地 Agent Runtime（Loop、上下文、Policy、AgentEvent）
  → 本地 Tool/Sandbox（Workspace、文件、Git、命令、Docker、浏览器、MCP）
  → 外部模型 Provider API（仅接收当前模型调用所需上下文）

本地 SQLite append-only AgentEvent
  → Run/Conversation/Project/TUI/Search 投影
  → 本地内容寻址 Artifact
```

- `my-agent` 默认绑定当前目录，也允许 `--workspace <path>`；显式恢复历史会话时必须校验工作区是否仍
  匹配，不能因为移动目录或符号链接变化静默扩大范围。
- 新增 `workspace.bound`/`workspace.rebound`（最终命名由 3.1 冻结）表达用户工作区事实；绝对路径标为
  restricted，只留在本地存储，不进入模型、普通日志、Trace 或 Metric。工具生命周期继续复用既有事件。
- TUI 是事件流的交互投影：关闭、崩溃或重启后从 SQLite 重建；审批、取消、steering、follow-up、retry、
  undo 和模型切换仍通过既有 Runtime 语义执行。
- 本地 Provider Key 继续由 Secret Reference/受限配置解析；已被 Git 忽略的 `.env` 只是开发兼容入口，
  不得读取后显示或写入事件、日志、代码和 Eval 证据。
- PostgreSQL、HTTP/WebSocket、Web UI 和容器/远程 adapter 可以继续存在，但都不是 TUI 启动依赖。

### 渐进子里程碑

| 顺序 | 子里程碑 | 用户获得的功能 | 最小验收范围 | 状态 |
|---|---|---|---|---|
| 3.1 | 本地产品边界与 TUI 技术切片 | 可以运行一个最小交互式终端原型，并明确哪些现有能力复用或替换 | 冻结当前目录 Workspace、SQLite 事实源、直接 Provider 调用、TUI/App port 边界、威胁模型和三个真实任务；用最小 spike 验证 Windows Terminal 下的流式刷新、输入、取消和测试可行性，技术选择以 spike 证据为准 | 完成 |
| 3.2 | 连续会话 TUI | 用户运行 `my-agent` 后可新建/恢复会话、流式对话、follow-up、steer、cancel 和切换模型 | TUI 消费真实 AgentEvent，不经 localhost HTTP；支持 `/new`、`/resume`、`/model`、`/compact`、退出恢复和结构化错误；窗口缩放、Unicode、长输出和键盘中断不破坏 Run | 完成 |
| 3.3 | 真实 Workspace 与代码理解 | Agent 默认理解当前项目，能搜索、读取文件和项目指令 | 当前目录/`--workspace`、规范路径、junction/symlink 防逃逸、`.gitignore`、`AGENTS.md`、敏感文件、大文件/二进制边界和跨会话绑定；上传式 Project 不再冒充本地 Workspace | 完成 |
| 3.4 | 文件修改、diff 与审批 | Agent 可提出并应用文件变更，用户在终端审阅 diff 后批准或拒绝 | 原子写入、并发修改检测、编码/换行保持、动作 digest 绑定实际 patch、拒绝路径逃逸、undo 和崩溃恢复；Prompt/摘要/项目指令不能自批 | 完成 |
| 3.5 | Git、命令、测试与 Sandbox 闭环 | Agent 能在真实仓库定位问题、修改、运行测试并根据失败继续修复 | 受控 cwd/env、进程树取消/超时、输出限额、Git status/diff、R0–R3；commit/push、安装、删除等高风险动作单独审批；local/container 同契约，Docker 不可用不静默降级 | 完成 |
| 3.6 | 本地 Agent 阶段验收 | 用户获得可安装、可恢复、可诊断的本地 TUI Agent | `uv tool install`/wheel 真实安装；文件、代码修复、Docker/浏览器中实际需要的任务连续两轮通过；Ruff、Pyright strict、全量测试、真实 DeepSeek、SQLite 重启恢复、真实终端、安全、脱敏和失败复现证据齐全 | 完成 |

3.1 只做足以确定 TUI 边界的短实验，不重写 Runtime；3.2 和 3.3 先形成每天可用的只读闭环；3.4 和 3.5
再开放本地副作用；3.6 关闭完整阶段。每一步都必须能独立使用和回归，不能一次性引入插件商店、云账号、
远程服务或新的平台层。

### 每个子里程碑的共同验收

- 同时定义用户流程、AgentEvent、Trace/Metric、脱敏规则、EvalCase、确定性成功条件和失败复现入口。
- 运行 Ruff、Pyright strict、受影响 unit/architecture/contract/replay/security 测试；涉及 TUI 时在真实
  Windows Terminal/PowerShell 验证，不用终端 mock 代替最终验收。
- 明确区分真实 Provider、真实本机、真实容器、模拟验证和跳过项；不得把“代码存在”当作可用证据。
- 所有副作用继续经过 Tool Contract、Policy、可信 preview/diff、必要审批、Workspace/Sandbox、幂等和
  恢复；Prompt、摘要、项目指令、网页、附件和模型输出均不是授权来源。
- 更新统一路线图和 Phase 3 实施记录；验证通过后再提交并推送，未通过项保持未完成。

### Phase 3 明确不做

- 自有云端 Runtime、账号系统、设备注册、跨设备同步、集中 Provider Gateway、远程派发、outbox、S3、
  分布式队列或远程 Sandbox。
- Electron、Tauri、原生 GUI、移动客户端以及为 TUI 增加内嵌 Office/图片编辑器。
- 自动上传、同步或备份整个本地目录；只有当前模型调用/工具明确需要的内容才能离开对应本地边界。
- 为了模仿 Pi 而移除现有 Policy、审批、Sandbox、幂等、恢复、Eval 或可观测性。
- 本地模型推理、完全离线模式、长期驻留 daemon、插件市场、跨项目个人记忆、Scheduler、A2A 和默认多
  Agent；这些必须由真实任务证明必要性。

### Phase 3 退出标准

- 新用户可在干净 Windows 环境安装，在一个现有 Git 项目根目录运行 `my-agent`，完成连续对话、代码
  检索、文件修改、diff 审批、测试/构建、失败迭代、取消和恢复，无需启动 Web 或 my-agent 云端服务。
- 本地 SQLite AgentEvent 是权威事实源；删除 TUI 展示状态后仍能重建 Conversation、Run、Workspace、
  审批和 Artifact，重启恢复不会重复已完成副作用。
- 路径/junction/symlink 逃逸、提示注入、Secret 泄漏、并发文件修改、取消竞态、进程遗留和容器降级
  测试通过；未经审批的高风险动作不会开始。
- 至少覆盖真实文件处理、代码修复和需要隔离的本地工具三类冻结任务，在同一版本连续两轮达到预登记
  完成率、正确性、安全、恢复、延迟和人工介入阈值。
- 真实 DeepSeek、SQLite、Windows Terminal、Git、Python 和 Docker 验证结果与模拟/跳过项明确分开；
  `.env` 和 Provider Key 不出现在事件、日志、终端回显、Trace、报告或提交内容中。

## Phase 4：云端化、个人化与长期任务（条件候选）

以下能力不自动在 Phase 3 后启动。满足对应触发条件后，重新拆分范围和退出标准：

| 候选能力 | 触发条件 | 仍需遵守的边界 |
|---|---|---|
| 云端 Runtime / 多设备同步 | 出现跨设备连续工作、团队共享、统一账号或本机关闭后继续运行的高频任务，且本地 Runtime 已通过 Phase 3 | 先从 Ports/Adapters 后增加远程 adapter；迁移 append-only 事实和幂等语义，不建立云端/本地双事实源 |
| 集中 Provider Gateway | 组织需要集中凭据、配额、路由、审计或计费，直接 Provider API 已成为真实障碍 | 本地核心仍可直连 Provider；Gateway 只实现既有 ModelProvider contract，不获得本地 Workspace 权限 |
| 远程 Sandbox/长任务 | 本机资源、隔离或持续运行时间不能满足冻结任务，且真实 Eval 证明远程执行有净收益 | 每次执行显式选择本地或远程；文件上传最小化，权限不继承，结果、取消和副作用可恢复 |
| 跨项目长期记忆 | 项目级文件、指令和确认事实仍导致一组高频任务反复失败，且配对 Eval 证明长期召回有显著净收益 | 来源、确认、作用域、冲突、纠错、删除、导出；敏感信息默认不写入 |
| 个人连接器 | 出现稳定高频的日历、邮件、消息或云盘任务，并能明确授权主体、动作和撤销/补偿语义 | 复用 Policy、Secret、审批、幂等、审计和恢复，不做万能账号权限 |
| Scheduler/主动任务 | 存在必须脱离当前 TUI 进程、跨小时运行、定时或等待 Webhook 的真实任务 | 持久状态、预算、暂停、通知、intent/result 和防重复副作用 |
| Worker/Durable Execution | 单进程恢复已经不能满足已确认长任务，或 PostgreSQL checkpoint 实现复杂度有明确证据 | 先最小 worker/lease；达到选型阈值后才评估 Temporal/Restate |
| Subtask/多 Agent/A2A | 单 Agent 在上下文隔离、并行、权限分离或独立验证上形成可测瓶颈 | 默认仍是单 Agent；只有配对收益大于成本和故障面才进入默认路径 |
| 桌面 GUI | 非技术用户、富媒体预览或可视化工作流成为高频刚需，且 TUI/外部查看器明显降低任务成功率 | GUI 必须复用应用端口、AgentEvent 和本地 Runtime；不能建立第二套权限或事实语义 |

## Phase 5：自动化改进与规模化发布治理（条件候选）

Regression Eval、失败复现、版本记录和人工发布门禁属于全阶段基础能力，继续维护。以下平台化能力暂不
建设：生产失败自动聚类、自动生成修改、Shadow Run、A/B、Canary、复杂 Feature Flag、完整统计发布
平台和自动回滚编排。

只有同时满足以下条件时才重新立项：有持续生产流量和足够失败样本；存在多人/多环境发布；普通 CI
与版本化 Eval 已无法控制回归；能够定义数据授权、Holdout、统计功效、审批和回滚责任。即使启动，
Agent 也只能提出变更候选，不能静默改写 Prompt、Skill、Tool、路由、权限或代码。

## 可观测性建设路径

可观测性不是最后补 Dashboard，而是从事件事实源逐阶段建设：

| 阶段 | 建设内容 | 必须证明 |
|---|---|---|
| Phase 0A | Append-only AgentEvent、错误事件、usage、重放和 NDJSON 事件流 | 一次 run 可以审计和重建 |
| Phase 0B | 最小 `observability` Protocol 和 OpenTelemetry adapter；run/model/tool Span、基础关联 ID、默认脱敏和本地测试 exporter | 三类关键操作可以关联；未授权 Prompt/Secret 不外泄 |
| Phase 1 | 补齐 turn/context/policy/approval/sandbox/storage Span、基础 Metrics、当时的 OTLP 导出；Web 时间线和 Token/成本/延迟/重试/审批/Artifact 面板 | 用户可以定位失败位置和成本来源；该阶段的 OTLP 与 Web 控制能力是历史验收证据 |
| Phase 2 | 研究来源、附件解析、文件/数据转换、代码修改、浏览器动作、Artifact 证据链；Web 展示计划/进度、Trace、成本、错误和恢复入口 | 用户能看懂 Agent 正在做什么、依据是什么、产物如何生成；研发能从失败结果定位到具体调用和环境 |
| Phase 3 | 增加 TUI、workspace、文件变更、本地进程、终端交互和应用启动/恢复指标；复用 run/turn/tool/approval 关联 | 每个本地动作能定位到 Conversation、Run、Tool 和工作区；绝对路径、终端/文件正文和 Secret 不进入默认 Telemetry |
| Phase 3 后当前基线 | TUI/CLI 负责交互；Web 只读展示 AgentEvent 执行链、RecentSpan Trace 树、P50/P95、Token/成本、来源和 Artifact；不装配 OTLP/Langfuse | 本机可定位单次失败且无观测后端运维依赖；restricted 内容必须显式选择，Telemetry 失败不影响 Runtime |
| Phase 4 条件项 | 若启动记忆/连接器/调度，则增加来源、授权、召回、队列、lease、通知和补偿指标 | 新能力仍可解释、可暂停、可恢复且不产生重复副作用 |
| Phase 5 条件项 | 若达到规模化发布门槛，则增加失败聚类、实验、发布门禁和回滚指标 | 质量退化和安全/成本异常能阻止推广 |

统一约束：AgentEvent 是运行事实源，OpenTelemetry 是可丢弃、可重建的观测投影；Telemetry 不得反向
控制领域状态。Prompt、工具参数/结果和模型内容不进入 Span/Metric。Web 可在用户显式选择 restricted
内容后，从本机 AgentEvent 读取完整诊断数据；这不等于 Telemetry 外发授权。

## 统一关联 ID 与观测语义

完整目标是让事件、Trace、Eval、日志、数据库记录和 Artifact 通过稳定 ID 关联：

```text
task_id
└─ eval_run_id（可选，普通用户运行不存在）
   └─ run_id
      ├─ workspace_id（可选，非工作区任务不存在）
      └─ attempt_id
         ├─ turn_id
         │  ├─ model_call_id
         │  ├─ tool_call_id
         │  └─ approval_id
         └─ artifact_id
```

| ID | 语义与稳定性 |
|---|---|
| `task_id` | 一个版本化任务定义；输入、附件、约束或成功条件改变时创建新版本 |
| `eval_run_id` | 一次数据集 + Runtime/模型配置的评测批次，可包含多任务和重复执行 |
| `run_id` | 一次 Runtime 状态机实例，是 AgentEvent stream 的主键 |
| `attempt_id` | 同一 task/config 的一次具体尝试；retry 与 changed-input 必须区分 |
| `turn_id` | 一次模型决策轮次，不能只依赖可变数组下标 |
| `model/tool/approval_id` | 一次外部调用或审批动作，保持幂等、错误和恢复关联 |
| `workspace_id` | 本地工作区的稳定引用；普通事件、模型和 Telemetry 只使用相对路径，绝对路径仅存在 restricted 本地事实中 |
| `artifact_id` | 内容寻址产物的稳定引用，关联创建事件、任务和最终证据 |

OpenTelemetry `trace_id/span_id` 是观测标识，不替代领域 ID。根 Span 必须携带 `run_id`；子 Span 携带
对应 turn/call ID；工作区任务携带 `workspace_id`；Eval Span 额外携带 task、dataset、eval run 和
attempt ID。本地异步任务、进程、HTTP、MCP 和 Sandbox 边界必须传播 Trace Context，并在无法保持
父子关系时使用 Span Link。

关联链分阶段落地：Phase 0B 只要求 `task_id（Eval 中）→ run_id → turn_id/tool_call_id`；Phase 1
补齐 model/approval/artifact 和 HTTP/MCP/Sandbox 传播；Phase 3 增加 workspace 与 TUI/本地进程关联；
只有 Phase 4 条件项实际启动时才补齐 device/worker/subtask 和跨端 Span Link；只有 Phase 5 条件项
实际启动时才增加发布与实验关联。不能为了提前得到完整 ID 链而创建尚不存在的领域对象。

项目自己的 Agent Telemetry Semantic Conventions 也分阶段扩展：

- Phase 0B：只定义 `agent.run`、`agent.model.generate`、`agent.tool.execute`，以及 ID、Provider/模型、
  Tool、状态、错误类别、Token 和耗时等低基数 Attribute；禁止把 Prompt、用户输入、工具正文或完整
  错误堆栈作为 Attribute。
- Phase 1：增加 turn、context、policy、approval、sandbox、storage Span，统一 Metric 名称、单位、
  维度上限、资源属性、Sampling、Baggage、Log 关联和 schema version。
- Phase 3：增加 TUI session、workspace resolve、local process 和 file mutation Span/Metric，通过低基数
  ID 关联 Run/Tool/Approval；绝对路径、终端输出、diff 和文件正文不得作为 Attribute。
- Phase 4 条件项：若实际启动 scheduler/worker/subtask，再增加长任务异步传播语义。
- Phase 5 条件项：若达到规模化发布门槛，再增加实验、发布和回滚语义。

## Langfuse 与外部观测后端策略

- OpenTelemetry API/SDK 仍是项目唯一 Span/Metric 语义；当前只接本机有界 `RecentSpanStore`。
- Phase 1 的 OTLP 三信号验证保留为历史证据，但当前本地产品不安装 OTLP exporter，也不部署 Collector、
  Langfuse、Tempo、Prometheus 或其他观测服务。
- Langfuse 不进入主 Runtime，也不是近期默认建设项。只有出现跨设备集中检索、长期趋势、多人协作或
  线上告警的真实需求时，才以可替换 adapter 重新评估 OTLP/Collector/Langfuse。
- 即使未来恢复外发，AgentEvent 和项目 Eval Repository 仍是事实源；外部 Trace/Score 只是投影。
- 绝对路径、终端内容、diff、Prompt、工具正文和 Secret 不得进入 Span/Metric；任何远端外发都必须
  显式启用、脱敏并有有界 flush/失败降级，不能让 Agent 失败或重复副作用。

## Eval 领域模型

Eval 从 Phase 0B 开始，但领域模型和治理能力按使用需要逐步增加。最终目标如下：

| 对象 | 首次需要 | 职责 |
|---|---|---|
| `EvalRecord` | Phase 0B | 一条轻量版本化记录，包含 task ID、输入/环境、成功条件、配置、trajectory、结果、指标和 grader/对照证据 |
| `EvalCase` / `EvalDataset` | Phase 1 | 拆分任务定义与 Capability/Regression 数据集，管理版本、冻结、变更和授权 |
| `EvalRun` / `EvalAttempt` | Phase 1 | 拆分批次配置与每次尝试，区分 retry、changed-input 和环境差异 |
| `GraderResult` | Phase 1 | 独立保存 grader 版本、证据和置信度 |
| 配对比较报告 | 0B 已有 SDK 原始报告；Phase 2 按需扩展 | 只在两侧身份、输入和权限等价且原始证据齐全时形成比较结论；当前不预建独立评测平台或强制新增 `PairedComparison` 领域对象 |
| `FailureClassification` | Phase 1 | execution/delivery/correctness/evidence/platform 分类、根因和候选回归任务 |
| `ReleaseGateResult` | Phase 5 条件项 | 达到规模化发布门槛后保存基线、候选、统计结果、阻断原因、例外审批、版本和回滚点 |

Phase 0B 只使用项目自有的 `EvalRecord` JSON/NDJSON 和简单 runner，不要求建立数据库平台或提前拆分
所有领域对象；Phase 1 在真实查询和回归需求出现后再规范化并引入 Eval Repository。对象形成后必须
保存 schema version、provenance 和不可变配置快照；Langfuse Score、CI 展示或 Dashboard 只是投影，
不能成为唯一记录。

## Eval 数据集治理

以下是完整目标。Phase 0B 只要求稳定 task ID、来源/授权、版本、成功条件以及 retry 与 changed-input
可区分；Phase 1 建设数据集分组、冻结、去重和迁移；Holdout、污染监测和长期保留策略在任务规模足以
支撑统计结论后再启用。

- 每个 Case 有稳定 ID 和版本；输入、附件、业务对象、约束、成功条件或允许副作用变化时产生新版本。
- 数据集按 `Capability`、`Regression`、`Holdout` 分组；Holdout 不用于日常 Prompt/Tool 调优。
- 保存任务来源、授权、敏感等级、创建/复核人、适用平台和失效条件。
- 使用内容哈希、任务家族和语义复核做去重；防止同一任务以轻微改写同时进入调优集和 Holdout。
- 生产失败先进入候选区，经脱敏、最小复现、成功条件确认和人工审核后才进入版本化数据集。
- Dataset 发布后冻结；新增、修改、废弃和迁移通过变更记录，不原地改写历史报告。
- 明确数据保留、删除、访问和导出策略；删除敏感源数据时，相关 Eval/Trace 使用可审计引用失效。
- changed-input 建立新 Case/version；同输入 retry 只产生新 Attempt，不能混淆为能力提升。

## 统计可靠性与 Grader 治理

Phase 0B 只报告全部尝试、通过率、P50/P95、Token、成本和人工介入，并优先使用确定性结果检查；不因
样本量不足伪造置信度。Phase 1 为日常回归增加重复运行、Flaky Case 和异常分类；只有 Phase 5 条件项
因真实规模化发布需求启动时，才在 A/B、Canary 和发布门禁前完成下列完整统计与 Judge 治理：

- Eval 前预注册主要指标、通过阈值、重复次数、随机种子、超时、预算、canonical attempt 和排除规则。
- 对非确定任务重复运行，报告样本量、均值/分位数、方差、置信区间和效果量，不只报告单次胜负。
- 定义 Flaky Case：结果波动超过阈值时不进入普通发布结论，先定位模型随机性、环境或 grader 问题。
- 延迟和成本报告 P50/P95 与异常值处理；超时、上游不可用和缺失数据单独分类，不静默删除。
- Grader 优先级固定为确定性环境检查 → trajectory/safety 检查 → 校准后的 LLM Judge → 人工抽样。
- LLM Judge 必须固定模型、Prompt 和版本，使用人工标注校准集测量一致性、偏差和漂移；Judge 变更自身
  也要版本化并回放历史样本。
- 主观任务记录多评审者一致性；高风险任务必须人工复核，不能仅由 LLM Judge 放行。
- 比较报告区分执行、交付、正确性、证据和平台影响，只记录一个主根因，避免同一故障重复扣分。

## SLI、SLO 与告警

Phase 0B 只从真实任务记录可获得的基线，不制定缺少样本支撑的正式 SLO。Phase 1 根据基线定义首版
产品 SLI/SLO 和告警；Phase 2 继续把可观测 Web 体验、任务质量、证据和产物指标作为重点；Phase 3
增加 TUI 响应、本地执行、审批、取消、Provider 网络失败和进程重启恢复。只有相应条件项启动后，才
增加长任务运行指标或把 SLO 与规模化发布阻断连接。正式 SLO 必须定义指标公式、
窗口、目标、最小样本量、数据来源、排除规则、告警等级、责任人、处理手册和发布影响。

| 类别 | SLI 示例 | SLO 用途 |
|---|---|---|
| 任务质量 | 完成率、正确率、证据完整率、Regression 通过率 | 判断 Agent 是否真正达到目标 |
| 可控性 | 取消生效时间、steering 生效率、审批越权率 | 保证用户可以停止和纠偏 |
| 连续性 | 恢复成功率、重复副作用数、checkpoint/replay 成功率 | 保证崩溃后安全继续 |
| 模型/工具 | 成功率、P50/P95、限流、重试、超时和 fallback | 定位 Provider/Tool 退化 |
| 成本 | 每任务 Token/费用、预算超限率、缓存收益 | 防止成本失控 |
| 可观测性 | Trace/Span/Event 关联完整率、Exporter 丢弃率、采集开销 | 确保问题真的可定位 |
| 安全 | 越权、秘密泄漏、Sandbox 逃逸、未经审批副作用 | 触发最高级阻断 |
| Eval 健康 | Flaky 比例、Judge 一致性、数据缺失和污染事件 | 防止错误评测驱动迭代 |

正式告警至少分提示、警告、阻断三级。秘密泄漏、越权、重复支付/发送、Sandbox 逃逸和已知回归默认阻断；
普通延迟或成本变化按预算和窗口判断。所有例外必须有期限、审批人和风险记录。

## 观测到评测再到发布的闭环

```text
线上或测试异常
→ AgentEvent + 脱敏 OpenTelemetry Trace/Metrics/Logs
→ SLO/告警或人工反馈
→ FailureClassification 与失败聚类
→ 候选 EvalCase
→ 最小复现、成功条件和副作用审核
→ 版本化 Capability/Regression Dataset
→ 修复候选
→ unit/contract/replay/security/fault-injection
→ paired eval + 统计比较 + ReleaseGateResult
→ Shadow Run / A-B / Canary
→ 发布或回滚
→ 持续观测
```

Phase 0B 只要求失败任务能够凭 Event/Trace 被人工复现并加入 Eval；不建立自动分类、数据集治理或
发布门禁。Phase 1 接入 CI、问题定位 UI 和 Regression Dataset；Phase 2 继续用人工审核的失败复现、
Regression Eval 和版本回滚支持能力迭代；Phase 3 将真实 TUI/Workspace/进程恢复故障转为版本化回归。
只有 Phase 4/5 对应条件项启动后，才扩展到长任务/Scheduler 或完整的统计比较、Shadow/A-B/Canary、
门禁和回滚。任何阶段都不能让线上异常直接修改 Prompt、Tool、Skill、路由或代码。

## 里程碑验收证据格式

每个阶段结束时按同一结构提交当期已经产生的证据，尚未进入建设阶段的对象标记“不适用”，不能为了
填满模板提前实现后续平台：

- 范围：版本化需求、未完成项、明确排除项和风险接受记录。
- 环境：操作系统、数据库、Sandbox、Provider、模型、Prompt、Tool、Skill 和 Runtime 版本。
- 测试：unit、architecture、contract、integration、replay、fault injection、security 和 eval 结果。
- 任务：稳定 task ID、输入与环境快照、成功条件、允许副作用、完整 trajectory、最终状态和 artifacts。
- 指标：七项北极星指标，以及完成/失败/取消、P50/P95、Token、成本、重试、恢复和人工介入。
- 对照：cross-agent/self-comparison/excluded 分类、全部尝试、canonical execution 和 grader 证据。
- 安全：越权、提示注入、秘密泄漏、Sandbox 逃逸、重复副作用和审计完整性结果。
- 兼容：旧事件/checkpoint/数据库/API 的读取、迁移、回滚或明确拒绝路径。
- 结论：达到的退出阈值、未解决疑点、负责人、日期和下一阶段输入。

## 跨阶段原则

- 不在任务语义尚不稳定时构建复杂多 Agent 拓扑。
- 不默认把全部历史向量化并永久保存。
- 不把本地进程 runner 宣称为安全容器。
- 不用“SDK 已支持”替代项目自己的恢复、安全和评测证据。
- 真实 Eval 从 Phase 0B 开始持续运行，不推迟到调度或自我改进阶段。
- Agent 框架、数据库 ORM、HTTP、Telemetry 等成熟基础设施可以使用，但不得成为核心 Agent 状态
  和行为语义的事实源。
- 保持模块化单体与 Ports/Adapters；没有扩缩容、故障隔离或所有权需求时不拆微服务。
- 不建立无边界 `common`/`utils`/`services`，不让 Provider、ORM、FastAPI 或框架类型进入核心协议。
- Redis、向量数据库、Temporal/Restate、A2A 和复杂多 Agent 都必须由真实指标证明必要性后引入。
- Runtime 与事实源默认位于本机；本地工作区遵循数据最小外发和用户可撤销授权。事件、Trace 和
  Artifact 必须可导出，任何 Provider 或未来云服务都不得扫描、同步或保留任务没有明确读取的本地文件。
- Windows 是首批平台，但路径、进程、Sandbox、Storage 和 Tool Protocol 保持跨平台并通过契约测试。
- 凭据只通过 Secret Reference/Capability Token 注入，永不进入普通事件、模型上下文或默认 Telemetry。
