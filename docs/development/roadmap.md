# 项目路线图

本文是项目阶段定义、当前状态和退出标准的唯一事实来源。技术调研、README 和完成记录只能引用
本文，不再各自定义另一套 Phase。

路线图采用渐进建设：早期阶段只实现验证下一步所需的最小能力，后续阶段再扩展为完整产品和治理
体系。某项能力从早期开始建设，不代表它的最终形态必须在早期一次完成。

## 状态口径

- `已完成`：全部退出标准都有可重复的自动测试、评测报告或端到端证据。
- `已完成（风险接受）`：可执行范围和其他退出标准已完成；仅保留因外部凭据等条件暂时无法
  消除、且由项目负责人明确接受的风险。风险项仍保持未勾选，后续取得条件后补证。
- `进行中`：已有部分实现，但至少一项退出标准尚未满足。
- `未开始`：可以有接口或实验代码，但尚未进入该阶段的验收。
- “代码存在”不等于“阶段完成”；真实 Provider、PostgreSQL、Sandbox 和恢复能力必须在对应环境验证。

## 当前状态

| 阶段 | 状态 | 当前结论 |
|---|---|---|
| Phase 0A：核心内核 | 已完成 | 最小 Agent 闭环、事件语义和模块边界成立 |
| Phase 0B：技术验证闭环 | 已完成（风险接受） | 30 个真实模型任务、SDK 配对、PostgreSQL、容器和最小观测已验证；仅三真实 Provider 凭据风险保留 |
| Phase 1：每天可用的单 Agent | 已完成（风险接受） | 1.1 至 1.11 和全部退出矩阵已完成；仅 OpenAI/Anthropic 真实凭据缺失风险保留 |
| Phase 2：个人化 | 未开始 | 只有长期记忆 Protocol |
| Phase 3：长任务与主动性 | 未开始 | 尚无 scheduler/worker |
| Phase 4：评测驱动的自我改进 | 未开始 | 尚无发布、实验和回滚闭环 |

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
| 四层记忆 | Working、Episodic、Semantic、Procedural，带来源、审批、纠错和遗忘 | 2 | 召回、冲突、删除、导出和注入测试 |
| Tool Runtime | 输入/输出 Schema、副作用、作用域、幂等、超时、并发、重试、风险 | 0A、0B、1 | Tool contract、安全和恢复测试 |
| 开放协议 | MCP Client、Agent Skills、按需 A2A 映射 | 1、2、3 | 协议兼容、权限、超时和恶意输入测试 |
| Policy 与审批 | R0–R3、最小权限、具体动作 preview/diff、二次确认和审计 | 0A、0B、1 | 越权、审批疲劳、拒绝和提示注入测试 |
| Sandbox 与凭据 | 进程/容器/远程 backend、workspace、网络 allowlist、资源限制、secret reference | 0A、0B、1 | Backend contract、逃逸测试和秘密泄漏扫描 |
| 持久化 | PostgreSQL 事件/投影/会话/工具/审批/记忆/Eval，SQLite 保持同一协议 | 0A、0B、1、3 | Migration、并发、恢复和 adapter contract |
| Durable Execution | Intent/result、checkpoint、worker、lease/queue、补偿，按需评估 Temporal/Restate | 3 | 跨进程/跨小时故障注入和防重证据 |
| Artifact 与搜索 | 内容寻址 Artifact、元数据/哈希/引用、会话全文搜索 | 1 | 完整性、去重、权限、检索和导出测试 |
| API 与客户端 | FastAPI、HTTP/SSE/WebSocket、CLI、React/Vite Web、后期 Tauri | 0A、1 | 版本化 DTO/事件兼容和端到端测试 |
| 可观测性 | OpenTelemetry + AgentEvent、统一 ID/语义、Trace、Metrics、脱敏、SLI/SLO、可选 Langfuse 和质量面板 | 0A、0B、1、3、4 | Span 关联、指标准确性、脱敏、SLO 告警和 Dashboard 验收 |
| 评测与对照 | Eval 领域模型、版本化数据集、统计规范、真实任务、grader、SDK paired eval、Capability/Regression/Holdout | 0A、0B，之后持续 | 可复现报告、置信度、Judge 校准、环境快照和发布门禁 |
| Scheduler/Subtask | 定时/事件触发、heartbeat、并发、权限衰减、上下文隔离、结果汇总 | 3 | Lease、取消、预算和收益配对评测 |
| 个人连接器 | 日历、消息、邮件、云盘等，统一权限和审计 | 2 | 沙箱/审批、幂等和真实任务测试 |
| 自我改进与发布 | 失败入 Eval、候选变更、Shadow/A-B、审批、版本、回滚和 provenance | 4 | 防回归门禁和一键回滚演练 |
| 工程治理 | Python/uv、Pydantic strict、Pyright/Ruff、模块化单体、Ports/Adapters | 全阶段 | 架构测试、类型检查和依赖锁定 |
| 产品与部署基线 | Local-first、Windows 优先、跨平台协议、本地/云模型、数据主权 | 0B、1，之后持续 | Windows/Linux 契约、离线模式和数据导出 |
| 北极星指标 | 完成率、可控性、连续性、个性化、速度/成本、扩展性、安全性 | 0B，之后持续 | 每次里程碑的统一指标报告 |

## 技术与架构约束

这些约束来自最初选型；改变它们需要单独 ADR、替换实验和回滚方案，不能在普通功能提交中隐式改变。

| 层 | 默认选择与边界 |
|---|---|
| 语言与依赖 | Python 3.12+（推荐 3.13）、`uv`、`pyproject.toml` 和锁文件 |
| 架构 | 模块化单体 + Ports/Adapters + 唯一 composition root，不首日拆微服务 |
| 异步 | `asyncio` + AnyIO；TaskGroup、timeout、cancel scope 和结构化并发 |
| Schema | Pydantic v2 strict + JSON Schema；事件、状态、工具、Provider 和 API 边界统一校验 |
| Model | 自有 `ModelProvider`；官方 SDK 仅在 adapter；目标覆盖 OpenAI、Anthropic、Google、OpenRouter 和本地 compatible |
| API/HTTP | FastAPI + Uvicorn + HTTP/SSE/WebSocket；HTTPX 用于 Provider、MCP 和普通 Web 工具 |
| Storage | PostgreSQL + SQLAlchemy 2 + Alembic；SQLite 是保持同一 Protocol 的本地 backend |
| Cache/Lock | Redis 按需引入；没有真实缓存、限流或分布式锁需求时不增加 |
| Artifact | 本地内容寻址目录，后续可替换 S3-compatible；数据库只存元数据、哈希和引用 |
| Sandbox | 独立进程、容器和可选远程 backend；API 进程不执行不可信或重计算任务 |
| Telemetry | OpenTelemetry + AgentEvent；Collector 可多路导出，Langfuse 是可选 LLM/Agent 后端；默认脱敏，Prompt/Tool 内容采集 opt-in |
| Eval | pytest、pytest-asyncio、Hypothesis 属性测试和自有 runner；覆盖结果、trajectory、恢复、成本和延迟 |
| 质量 | Ruff + Pyright strict + 架构依赖测试 + adapter contract + replay |
| UI | TypeScript + React + Vite；Tauri 后期作为薄壳；只依赖版本化事件和 JSON Schema |
| Durable | MVP 使用 PostgreSQL checkpoint + worker；按真实复杂度再评估 Temporal/Restate |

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
不提前建设 Phase 1 的产品能力或 Phase 4 的完整治理平台。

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
- 客户端：CLI 与 React + Vite Web 工作台共用自有事件协议；桌面端只预留 Tauri 薄壳，不承载状态。
- 可观测产品化：实时展示 run/turn/model/tool/approval Span、事件时间线、错误、重试、Token、成本、
  延迟、压缩、artifact 和审批等待；补齐基础 Metrics、正式 Semantic Conventions、SLI/SLO、脱敏
  Trace/审计和通用 OTLP 导出。Langfuse 只作为可选后端，在不改变 Runtime 的前提下接入。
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
介入和 0 安全失败。SQLite 与真实 PostgreSQL、local 与既有真实 container、HTTP/SSE/WebSocket、CLI/Web
以及五类工具矩阵成立；本地 OpenAI-compatible endpoint 完成真实 loopback fallback。OpenAI 与 Anthropic
adapter contract 通过，但因没有相应真实凭据未调用其云端 endpoint；项目负责人已提前接受该外部条件风险，
所以 Phase 1 按“已完成（风险接受）”关闭，而不是宣称三家云 Provider 都已真实验证。

## Phase 2：真正的个人化（未开始）

- Working Memory：当前任务消息、计划和工具结果自动保存，与上下文压缩共同工作。
- Episodic Memory：过去会话、事件、artifact 和任务结果，使用 PostgreSQL 全文检索和元数据过滤。
- Semantic Memory：用户偏好、实体和项目事实；记录来源、置信度、创建/确认时间和作用域，支持冲突合并。
- Procedural Memory：脚本、模板和 Agent Skills 渐进加载，不把全部过程知识常驻上下文。
- 记忆治理：建议、staging、diff、审批、纠错、冲突、过期、遗忘、删除、导出和 provenance；
  敏感信息默认不进入长期记忆。
- 检索策略：全文检索优先，只有真实 Eval 证明召回不足时才增加 embedding/向量索引。
- Agent Skills：读取、安装、版本、安全扫描和审批更新；从成功/失败 trajectory 只生成改进建议，
  不静默改写 Skill、Prompt 或代码。
- 个人连接器：日历、消息、邮件、云盘等共用 Policy、Sandbox、Secret、幂等、审计和 Eval 协议。
- 个性化可观测性：记录记忆检索/写入命中率、冲突、审批、过期和来源；敏感内容保持脱敏。

退出标准：四层记忆和 Skill 均可查看、纠正、删除、导出和追溯；提示注入不能绕过写入审批；
连接器通过权限、幂等和恢复测试；真实个人任务评测证明个性化提高成功率且没有不可接受的错误记忆。

## Phase 3：长任务与主动性（未开始）

- Scheduler/Worker：PostgreSQL 持久队列、run lease、owner、心跳、取消、重试、退避、优先级和补偿。
- Durable Execution：checkpoint 只引用事件序号；有副作用操作先写 intent 再写 result；支持可靠等待、
  定时器、Webhook 和后台通知。
- 主动任务：定时、事件触发和外部 Webhook 都必须有来源、权限、预算、可暂停入口和通知策略。
- Subtask：仅在上下文独立、权限不同、可并行、需要不同模型或独立验证时创建；支持上下文隔离、
  最小权限、权限衰减、预算、并发限制、取消、结果汇总和 artifact 传递。
- A2A：先维护 task/message/artifact 映射边界，只有出现真实远程独立 Agent 需求时实现 server/client。
- Durable Runtime 选型：只有跨小时/跨天、可靠消息、补偿或自有 worker 复杂度达到预设条件时，
  才配对评估 Temporal、Restate；不得替换自有事件、状态、幂等和评测语义。
- 调度可观测性：队列深度、等待时间、lease 争用/过期、heartbeat、worker 健康、重试、补偿、
  子任务关键路径和通知结果均进入 Trace/Metrics。

退出标准：跨进程、跨小时任务通过断网、进程终止、worker 丢失和重复投递故障注入；无重复副作用；
租约过期、取消、可靠等待和补偿均有确定语义；监控能定位卡住任务；子任务只有在配对评测证明
成功率或延迟收益大于成本和故障面时才进入默认路径。

## Phase 4：评测驱动的自我改进（未开始）

- 生产失败进入候选 Eval，不直接修改 Prompt 或 Skill。
- Prompt、Tool Description、Context Policy、模型路由和 Skill 变更先跑离线 Eval。
- Shadow Run/A-B Test、Canary、Feature Flag、版本发布、完整 provenance 和一键回滚。
- Skill 修改通过静态检查、Sandbox、Regression Eval 和用户审批。
- 失败聚类、根因、置信度和未解决疑点；区分执行、交付、正确性、证据和平台影响，避免重复扣分。
- 完整统计与 Grader 治理：Holdout/污染检查、重复运行、置信区间、方差、效果量、Flaky Case、
  异常/缺失数据处理以及校准后的 LLM Judge。
- `ReleaseGateResult` 保存阈值、统计结论、阻断原因、例外审批、发布版本和回滚点。
- 质量面板关联完成率、trajectory、恢复、Token、成本、P50/P95、人工介入、安全和可复现性趋势。
- 可观测告警连接发布门禁：已知回归、秘密泄漏、越权、成本失控或恢复失败会阻止推广。

退出标准：每次自动建议都有来源、离线证据、审批和回滚点；发布门禁可阻止已知回归；任何自我改进
都不能扩大权限或绕过安全策略；Shadow/A-B 结果可复现，回滚演练通过。

## 可观测性建设路径

可观测性不是最后补 Dashboard，而是从事件事实源逐阶段建设：

| 阶段 | 建设内容 | 必须证明 |
|---|---|---|
| Phase 0A | Append-only AgentEvent、错误事件、usage、重放和 NDJSON 事件流 | 一次 run 可以审计和重建 |
| Phase 0B | 最小 `observability` Protocol 和 OpenTelemetry adapter；run/model/tool Span、基础关联 ID、默认脱敏和本地测试 exporter | 三类关键操作可以关联；未授权 Prompt/Secret 不外泄 |
| Phase 1 | 补齐 turn/context/policy/approval/sandbox/storage Span、基础 Metrics、OTLP 导出；Web 时间线和 Token/成本/延迟/重试/审批/Artifact 面板 | 用户可以定位失败位置和成本来源 |
| Phase 2 | 记忆检索/写入/冲突/审批/过期、Skill 和连接器指标 | 能解释个性化信息从哪里来、为何生效 |
| Phase 3 | 队列、lease、heartbeat、worker、补偿、通知和 subtask 关键路径 | 能发现并恢复卡住、丢失或重复任务 |
| Phase 4 | Eval 趋势、失败聚类、根因、A/B、Canary、发布门禁和告警 | 质量退化和安全/成本异常能阻止推广 |

统一约束：AgentEvent 是运行事实源，OpenTelemetry 是可丢弃、可重建的观测投影；Telemetry 不得反向
控制领域状态。Prompt、工具参数/结果和模型内容默认不导出，只有明确配置后才能采集。

## 统一关联 ID 与观测语义

完整目标是让事件、Trace、Eval、日志、数据库记录和 Artifact 通过稳定 ID 关联：

```text
task_id
└─ eval_run_id（可选，普通用户运行不存在）
   └─ run_id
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
| `artifact_id` | 内容寻址产物的稳定引用，关联创建事件、任务和最终证据 |

OpenTelemetry `trace_id/span_id` 是观测标识，不替代领域 ID。根 Span 必须携带 `run_id`；子 Span 携带
对应 turn/call ID；Eval Span 额外携带 task、dataset、eval run 和 attempt ID。异步任务、进程、
HTTP、MCP、Sandbox 和 Worker 边界必须传播 Trace Context，并在无法保持父子关系时使用 Span Link。

关联链分阶段落地：Phase 0B 只要求 `task_id（Eval 中）→ run_id → turn_id/tool_call_id`；Phase 1
补齐 model/approval/artifact 和 HTTP/MCP/Sandbox 传播；Phase 3 补齐 attempt、worker、subtask 和 Span Link；
Phase 4 补齐 eval run、发布与实验关联。不能为了提前得到完整 ID 链而创建尚不存在的领域对象。

项目自己的 Agent Telemetry Semantic Conventions 也分阶段扩展：

- Phase 0B：只定义 `agent.run`、`agent.model.generate`、`agent.tool.execute`，以及 ID、Provider/模型、
  Tool、状态、错误类别、Token 和耗时等低基数 Attribute；禁止把 Prompt、用户输入、工具正文或完整
  错误堆栈作为 Attribute。
- Phase 1：增加 turn、context、policy、approval、sandbox、storage Span，统一 Metric 名称、单位、
  维度上限、资源属性、Sampling、Baggage、Log 关联和 schema version。
- Phase 3：增加 scheduler/worker/subtask 的异步传播和 Span Link 语义。
- Phase 4：增加 eval、实验、发布和回滚语义。

## Langfuse 定位与后端策略

- OpenTelemetry 是项目唯一观测埋点和上下文传播标准。
- Phase 0B 不接入 Langfuse，也不以 Collector 部署作为退出条件；先通过本地 exporter 证明埋点、关联和脱敏正确。
- Phase 1 在通用 OTLP 导出稳定后，可引入 OpenTelemetry Collector 负责接收、脱敏、采样、批处理和多路导出。
- Langfuse 是可选的 LLM/Agent Trace、Session、Generation、Score 和 Eval 分析后端，不进入核心 Runtime。
- Langfuse 中的 Trace/Score 是观测或评测投影；AgentEvent 和项目自己的 Eval Repository 才是可恢复、
  可迁移的事实源。
- 通用系统 Trace 可同时导出到 Tempo/Jaeger/Datadog；Metrics 导出到 Prometheus 等后端；Logs 导出到
  本地或通用日志后端。启用或移除 Langfuse 不修改 Runtime、Event、Eval 或 Tool Schema。
- 云端 Langfuse 只能接收脱敏且获准的数据；Local-first 默认支持自托管或完全关闭外发。
- CLI 等短生命周期进程退出前必须 flush；Exporter 失败不能让 Agent 运行失败，并记录丢弃/重试指标。

## Eval 领域模型

Eval 从 Phase 0B 开始，但领域模型和治理能力按使用需要逐步增加。最终目标如下：

| 对象 | 首次需要 | 职责 |
|---|---|---|
| `EvalRecord` | Phase 0B | 一条轻量版本化记录，包含 task ID、输入/环境、成功条件、配置、trajectory、结果、指标和 grader/对照证据 |
| `EvalCase` / `EvalDataset` | Phase 1 | 拆分任务定义与 Capability/Regression 数据集，管理版本、冻结、变更和授权 |
| `EvalRun` / `EvalAttempt` | Phase 1 | 拆分批次配置与每次尝试，区分 retry、changed-input 和环境差异 |
| `GraderResult` / `PairedComparison` | Phase 1 | 独立保存 grader 版本、证据、置信度、两侧等价条件和比较结论 |
| `FailureClassification` | Phase 1 | execution/delivery/correctness/evidence/platform 分类、根因和候选回归任务 |
| `ReleaseGateResult` | Phase 4 | 基线、候选、统计结果、阻断原因、例外审批、版本和回滚点 |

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
样本量不足伪造置信度。Phase 1 为日常回归增加重复运行、Flaky Case 和异常分类；Phase 4 在 A/B、Canary
和发布门禁前完成下列完整统计与 Judge 治理：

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
产品 SLI/SLO 和告警；Phase 3 增加长任务运行指标；Phase 4 才把 SLO 与发布阻断连接。正式 SLO 必须
定义指标公式、窗口、目标、最小样本量、数据来源、排除规则、告警等级、责任人、处理手册和发布影响。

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
发布门禁。Phase 1 接入 CI、问题定位 UI 和 Regression Dataset，Phase 3 覆盖长任务和 Scheduler，
Phase 4 才完成图中的统计比较、Shadow/A-B/Canary、门禁和回滚。任何阶段都不能让线上异常直接修改
Prompt、Tool、Skill、路由或代码。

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
- Local-first 和数据主权是默认值；事件、记忆、Trace 和 Artifact 必须可导出，云同步不能改变本地语义。
- Windows 是首批平台，但路径、进程、Sandbox、Storage 和 Tool Protocol 保持跨平台并通过契约测试。
- 凭据只通过 Secret Reference/Capability Token 注入，永不进入普通事件、模型上下文或默认 Telemetry。
