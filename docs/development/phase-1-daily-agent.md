# Phase 1 每天可用的单 Agent 实施记录

最近更新：2026-09-13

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

## 1.2a 事件信封、因果链与基础不变量（已完成）

### 功能与原理

- 每条 v3 `AgentEvent` 新增 `parent_event_id`。同一 Run 内自动指向前一事件；Follow-up 的
  `run.started` 指向父 Run 的最后事件，因此可以从任意事实追溯直接原因，但事实源仍只有 append-only
  AgentEvent。
- EventStore 在追加时原子解析父事件，拒绝错误父链接、跨 Conversation 链接、终态后的继续写入和
  Follow-up 分叉。Reducer 读取前再校验连续 sequence、唯一 `run.started`、终态位置及 v3 因果链，防止
  被篡改或不完整的事件静默产生错误状态。
- 新增 `public/internal/sensitive/restricted` 数据分级。该字段只描述最小披露等级，不是权限或
  capability；Prompt、摘要和调用方不能借此扩大权限。包含用户/模型正文、工具参数/结果和错误的事件
  默认 `sensitive`，纯生命周期元数据才可标为 `internal`。
- v1/v2 JSON 缺少新字段时仍能直接解析，并保守回退为 `sensitive`。Alembic `0003` 为既有 SQLite 或
  PostgreSQL 行补齐 Run 内及 Follow-up 跨 Run 因果链，同时保留原 `schema_version`，不会把历史事件
  伪装成新事件。

### 事件、API 与迁移语义

- 新写入事件的 schema version 提升到 3，只增加信封字段，不改变现有 EventType 或 payload。
  REST/CLI 继续返回同一 `AgentEvent` 结构，新增字段属于兼容性扩展；v1/v2 导出仍可读取。
- 没有提前加入 `message.delta`、`run.cancelled`、`tool.progress` 或 `artifact.created`：它们分别由流式控制、
  Tool Contract 和 Artifact 子里程碑的真实生产者落地，避免“枚举存在”被误报为功能完成。
- 当前系统尚无 Checkpoint 领域对象，因此本切片的 Checkpoint 兼容项为“不适用”，不能用空模型或测试桩
  冒充完成。未来 Checkpoint 只能引用事件序号/ID，并可由 AgentEvent 重建。

### 可观测性、指标与脱敏

- `agent.run` Span 新增低基数 `agent.event.schema_version=3`。`parent_event_id`、sensitivity 和任何正文
  都不默认导出为 Trace Attribute；OpenTelemetry 白名单继续丢弃未知字段、Prompt、工具内容和完整错误。
- 定义两个回归指标：`event_causal_link_completeness`（应为 100%）和
  `event_sensitivity_missing_total`（应为 0）。当前由事件协议 Eval/契约测试计算，正式 Metrics exporter
  仍由 1.10 统一实现，不能把测试计数表述成生产 SLO。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_event_protocol_cases.json` 包含新 Run 链、Follow-up 跨 Run 链和 v1 旧事件
读取三类 Case。成功条件是：所有 v3 事件形成无断点因果链；内容事件均为 sensitive；Follow-up 指向父
Run 末事件；Conversation 可重建；旧事件缺少新字段时仍可读取且不会被降级公开。

失败可以通过 `conversation_id → run_id → sequence/id/parent_event_id` 定位首个断点，通过
`schema_version + sensitivity + EventType` 重放分类决策。迁移问题可从旧库副本重新执行 `0002 → 0003`；
测试和验收脚本只输出状态与布尔值，不输出正文、工具内容或凭据。

### 明确排除项

- model_call_id、approval_id 和更细的暂停/恢复配对不变量留给 1.2b；artifact_id 留给 1.8 的真实
  Artifact 生命周期。
- 流式 delta、取消、steering、retry/undo、Tool progress、Checkpoint、投影表、全文检索、Metrics 后端
  和 Web 时间线均未在本切片实现。
- sensitivity 不执行授权；真正的导出过滤、会话权限和 secret reference 由 1.7/1.8/1.9 实现。

### 验收证据（2026-09-13）

真实验证：

- DeepSeek `deepseek-v4-pro` 连续会话验收再次通过：两次独立 Run completed、跨进程 SQLite 重开、精确
  回忆、Conversation/parent-run 链、v3 event causal chain 与内容敏感级别全部通过。脚本未打印模型正文
  或 Key。
- 真实 SQLite 执行 `0001 → 0002 → 0003` 及 v1 数据回填、重开恢复、终态写保护通过。

模拟与离线验证：

- 完整常规套件 51 项通过；5 项依赖显式外部环境的测试在常规运行中跳过。
- 3 个版本化事件协议 EvalCase 全部通过；内存/SQLite 契约、不变量篡改样本、v1 保守读取、Trace 白名单
  和 Conversation 恢复均有自动回归。
- Ruff 通过；Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 当前主机没有 Docker Desktop 或本地 PostgreSQL，故 `0003` 的真实 PostgreSQL 升级及跨进程恢复本轮
  明确跳过；1.1/0B 的真实 PostgreSQL 证据只能沿用，不能冒充 `0003` 已在 PostgreSQL 新验证。迁移使用
  SQLAlchemy/Alembic 跨方言操作且 PostgreSQL 契约保留为显式环境测试，后续有环境时必须补跑。
- Docker Sandbox 和第二、第三 Provider 本切片未改动，沿用 Phase 0B 风险结论，不计为本次新验证。

## 1.2b 调用/审批关联与转换不变量（已完成）

### 功能与原理

- 每次真实 Provider 调用在 `model.started` 前生成 `model_call_id`，同一次调用的
  `model.completed/model.failed` 复用该 ID；不同轮次和恢复重试必须使用新 ID。
- 每次需要人工授权的工具动作在 `tool.approval_required` 前生成 `approval_id`，同一次审批的
  `run.paused` 和用户产生的 `tool.approved/tool.denied` 复用该 ID。Policy 自动拒绝没有冒充人工审批。
- `RunState.pending_model_call_id/pending_approval_id` 都是事件重放投影。系统没有新增可变调用表或审批表，
  也没有让 Trace 反向控制 Runtime。
- 恢复发现悬空 model call 时，先以原 ID 追加 `model.failed(category=interrupted)`，再以新 ID 重试；发现
  `tool.approval_required` 已落盘而 `run.paused` 尚未落盘时，只补暂停事实并等待用户，不执行工具。
- 写入端拒绝缺少必需关联 ID 或把 ID 放到错误事件类型；读取端校验 started/result、
  required/paused/decision 的一一配对，ID 不一致或终态仍有悬空调用时明确失败。

### 事件、状态与兼容变化

- `AgentEvent` schema version 提升到 4，新增可选 `model_call_id`、`approval_id`，没有新增 EventType。
  Alembic `0004` 添加可查询索引；历史事件保持 NULL，不伪造新的持久事实。
- v1-v3 事件读取时对悬空 model/approval 使用 `event.id` 派生的稳定 UUID 投影，使升级前暂停 Run 可继续
  恢复。该兼容 ID 不回写旧事件；新追加的 v4 结果会显式携带它。
- API/CLI 返回结构是加字段的兼容扩展。RunState 新字段仍可完全从 AgentEvent 重建。

### 可观测性、指标与脱敏

- `agent.model.generate` Span 携带 `agent.model.call.id`；审批恢复对应的 `agent.run` Span 携带
  `agent.approval.id`。两者都是随机 UUID，不含 Prompt、审批原因、工具参数或结果。
- 定义回归指标：`model_call_correlation_completeness`、`approval_correlation_completeness` 应为 100%，
  `orphan_model_call_total`、`orphan_approval_total`、`recovered_interrupted_model_call_total` 用于定位异常。
  当前由事件 Eval/测试计算，正式 exporter 仍在 1.10。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_correlation_cases.json` 覆盖正常模型调用、人工拒绝和模型调用中断恢复。
成功条件是 started/result ID 配对、required/paused/decision ID 配对、中断事实使用旧 ID、重试使用新 ID，
且审批恢复不执行未经用户批准的工具。

失败可按 `run_id → turn_id → model_call_id` 或 `run_id → tool_call_id → approval_id` 定位。悬空 ID、首个
不匹配 sequence 和恢复产生的 interrupted 事件足以重放；Trace 只用于加速定位，不是恢复依据。

### 明确排除项

- 本切片不实现 Provider token streaming、`message.delta`、`run.cancelled`、steering、retry/undo 或
  WebSocket；它们现在可以依赖稳定调用 ID 在 1.3 渐进实现。
- 不实现 artifact_id、Tool progress、正式审批 Span/指标后端、投影表、Checkpoint 或 Web UI。
- 模型调用中断后的自动重试沿用单 Run 最大轮次，尚无时间/费用硬预算；这些限制属于 1.4。

### 验收证据（2026-09-13）

真实验证：

- DeepSeek `deepseek-v4-pro` 两轮连续会话再次通过；所有真实 model started/result 都有非空且正确配对的
  model_call_id，跨进程 SQLite 重开、上下文回忆和 event causal chain 仍通过，脚本只输出状态和布尔值。
- SQLite 真实执行 `0001 → 0004`、进程重开、审批中断安全恢复、模型中断关闭后重试和非幂等副作用抑制。

模拟与离线验证：

- 完整常规套件 60 项通过；5 项依赖显式外部环境的测试跳过。
- 3 个版本化关联 EvalCase 全部通过；关联字段写入契约、配对不变量、旧事件稳定投影、OpenTelemetry
  白名单和恢复故障窗口均有自动测试。
- Ruff 通过；Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 当前主机仍无 Docker Desktop/本地 PostgreSQL，`0004` 的真实 PostgreSQL 迁移和跨进程恢复明确跳过；
  0B/1.1 PostgreSQL 结果仅沿用，不作为本轮新证据。
- 本切片没有修改 Sandbox；第二、第三个真实 Provider 凭据风险维持原接受结论。

## 后续状态

下一子里程碑是 1.3a“可取消的流式 Runtime 最小闭环”。先确定 Provider stream、`message.delta` 与
`run.cancelled` 的安全点语义，再接 HTTP SSE；WebSocket steering、retry/undo 和完整 Web 控制面不会与
首个流式切片捆绑。Phase 1 仍为“进行中”。
