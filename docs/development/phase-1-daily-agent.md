# Phase 1 每天可用的单 Agent 实施记录

最近更新：2026-09-10

本文记录 Phase 1 各渐进子里程碑的实现与证据。阶段范围、状态和退出标准仍以
[项目路线图](roadmap.md)为唯一事实来源；本文不能单独把 Phase 1 标记为完成。

## 范围审查与复用结论

Phase 0B 已提供可直接复用的 Provider Gateway、透明压缩、工具 Schema/幂等与恢复、SQLite/PostgreSQL
EventStore、Docker Sandbox、最小 OpenTelemetry 和 Eval Runner。本阶段不复制这些实现，而是在其公开
Protocol 与唯一 composition root 上增加产品能力。

开始 1.1 前的主要差距是：没有 Conversation/Session、已完成 Run 不能接收后续消息、没有流式文本 delta
及取消/steering/retry/undo、事件信封和状态不变量不完整、路由与硬预算不足、上下文仍有摘要套摘要及
重复全量重放风险、五类工具和完整权限/Artifact/API/Web/Metrics/Eval 治理尚未形成产品闭环。完整建设
顺序已写入路线图，避免用首个切片替代整个 Phase 1。

## 1.1 持久连续会话与 Follow-up（已完成）

### 功能与原理

- 初始用户消息创建一个 Conversation 和第一个 Run；`conversation_id` 初始等于首个 `run_id`。
- 每次 Follow-up 创建新的 Run，通过 `parent_run_id` 指向会话尾部 Run。已完成 Run 保持终态，不以
  “重新打开终态”的方式破坏状态机语义。
- 只有最新 Run 为 `completed` 或 `failed` 时可以 Follow-up；`running`/`paused` 必须先完成、恢复或处理
  审批。数据库对非空 `parent_run_id` 建唯一索引，拒绝两个写者从同一父 Run 并发分叉。
- `ConversationProjection` 每次从同一 `conversation_id` 的 AgentEvent 重建。数据库没有新增可变
  Conversation 状态表，投影仍可全部丢弃后重建。
- Follow-up 模型上下文只选择先前 Run 的原始用户输入与 `message.completed` 助手消息，再附加当前
  Run 自己的用户消息、工具调用和工具结果。默认最多携带最近 20 条先前消息，可通过
  `MY_AGENT_CONVERSATION_HISTORY_MAX_MESSAGES` 调整。
- 跨 Run 不携带旧工具调用、工具结果、审批状态或 `context.compacted` 摘要。因此 Prompt/摘要不能继承
  权限，已执行副作用不会因 Follow-up 被重放，也不会把上一 Run 的摘要继续压成“摘要的摘要”。
- `AgentService`、REST `POST /v1/conversations/{conversation_id}/messages`、REST
  `GET /v1/conversations/{conversation_id}` 和 CLI `follow-up` 共用同一 Runtime 语义。

### 事件与兼容变化

- `AgentEvent` 信封升级为 schema version 2，新增可选 `conversation_id` 与 `parent_run_id`。新事件总是
  持久化 `conversation_id`；只有 Follow-up Run 的 `run.started` 写入 `parent_run_id`。
- 本切片不新增 EventType。用户发起消息仍由 `run.started.payload.input` 表达，助手完整消息继续使用
  `message.completed`；流式 `message.delta` 留给 1.2/1.3，避免提前定义未经流式 Provider 验证的语义。
- Alembic `0002` 为事件表增加两列、回填所有 Phase 0 历史事件的 `conversation_id=run_id`，并增加
  conversation 查询索引和 parent 唯一索引。v1 事件仍保留 schema version 1 并可重放。
- `RunState` 增加 `conversation_id` 与 `parent_run_id`，但仍只由当前 Run 的事件重建；Conversation 是
  另一种可重建投影，不是第二事实源。

### 可观测性、指标与脱敏

- `agent.run` Span 新增白名单属性 `agent.conversation.id`，`agent.operation=follow_up` 标识追加消息；
  `run_id`、`turn_id` 和 `tool_call_id` 语义保持不变。
- Prompt、用户输入、历史消息、工具参数/结果、异常正文和 Secret 仍不进入默认 Trace。会话 ID 是随机
  UUID，不包含用户内容。
- 本切片的验收指标定义为 Follow-up 完成率、跨 Run 上下文回忆通过率、会话链完整率和重复父链接拒绝
  数。当前由 AgentEvent、确定性 Eval 和存储契约测试计算；通用 Metrics exporter 与正式 SLI/SLO 在
  1.10 实现，不能把本次小样本当作正式产品 SLO。

### EvalCase、成功条件与回归

版本化数据集 `tests/evals/phase1_conversation_cases.json` 包含 3 个确定性连续会话任务，覆盖跨 Run 精确
回忆、用户修正后采用最新事实、普通追问。成功条件为：

- 每条消息产生不同 `run_id`，全部共享同一 `conversation_id`，父链接形成无分叉链。
- 每个 Run 进入 `completed`，输出与预登记值完全一致。
- Follow-up 请求中存在要求的先前原始消息，且 Conversation 投影可从完整 AgentEvent 重建。
- 有界历史选择不携带压缩摘要或旧工具/审批状态。

失败可通过 Conversation API 导出的事件、`conversation_id → run_id → parent_run_id/turn_id` 关联和
`model.started.conversation_history` 的策略、条数与上限复现。正文默认只保存在本地 AgentEvent，不进入
Trace；模型实际请求可由同一事件投影和版本化配置重新构造。

### 明确排除项

- 不包含同一 Run 运行中的 steering、排队 Follow-up、取消、retry/undo 或流式 Follow-up；这些依赖
  1.2/1.3 的事件与安全点语义。
- 不包含 conversation-wide Token budget、摘要信任等级、压缩来源链或可重建 checkpoint；当前仅做
  最近消息数边界，完整上下文治理属于 1.5。
- 不包含 Conversation 独立状态表、全文搜索、Artifact、Web 工作台、认证、WebSocket、Metrics 后端、
  Redis、向量库、Temporal/Restate、A2A 或多 Agent。
- Follow-up 可在新 Run 选择不同模型名，但 Provider adapter 仍由进程级 composition root 决定；不能
  宣称已完成跨 Provider 动态切换与 fallback。

### 验收证据（2026-09-10）

真实验证：

- DeepSeek `deepseek-v4-pro`：首轮记住受控验证码，关闭第一个 Runtime container 后用同一 SQLite
  事件库重新装配，再执行 Follow-up；两个 Run 均 completed、ID 不同、Conversation/parent 链正确，
  第二轮精确回忆通过。`scripts/verify_phase1_conversation.py` 可重复执行；脚本只输出状态和布尔结果，
  不保存模型正文或凭据。
- PostgreSQL 17.11：真实数据库上执行 `0002`、Conversation EventStore 契约和原有跨进程审批/副作用
  恢复测试，8 项通过；没有重复副作用。

模拟与离线验证：

- 完整常规套件 46 项通过；5 项依赖显式外部环境的测试在常规运行中跳过。
- 3 个版本化连续会话 EvalCase 全部通过；SQLite API、v1→v2 migration、投影重建、历史边界、并发
  防分叉和 Trace 脱敏均有自动测试。
- Ruff 通过；Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 常规套件未启用 Docker 环境测试；本切片没有修改 Tool/Sandbox 路径，Phase 0B 的真实 Docker 证据
  沿用，不把本次跳过表述为新通过。
- 没有第二、第三个真实 Provider 凭据；该 Phase 0B 风险接受保持不变。本切片不依赖它们，也未将
  fake-wire contract 当作真实 Provider 验证。

## 后续状态

下一子里程碑是 1.2“事件协议与状态不变量”。在它完成前，不实现依赖未定语义的完整取消、delta、
tool progress、retry/undo 或 WebSocket 控制面。Phase 1 仍为“进行中”。
