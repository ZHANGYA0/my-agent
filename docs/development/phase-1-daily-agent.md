# Phase 1 每天可用的单 Agent 实施记录

最近更新：2026-09-14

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

## 1.3a 可取消的流式 Runtime（已完成）

### 功能与原理

- 新增 Provider 无关的 `ModelStreamEvent(text_delta/completed)` 和可选 `StreamingModelProvider` 端口。
  OpenAI-compatible/DeepSeek Responses 与 Anthropic Messages adapter 使用各自 SDK 真流；只实现旧
  `generate()` 的 Provider 自动降级为一次 delta 加 completed，不破坏现有测试或自定义 adapter。
- Runtime 在最终 `model.completed/message.completed` 之前逐条持久化 `message.delta`。`RunState` 只投影
  `partial_output`，最终对话历史仍只采信 `message.completed`，因此断流片段不会冒充完整助手消息。
- `cancel(run_id)` 追加唯一 `run.cancelled` 终态，重复调用返回同一事件。模型生成态和等待审批的暂停态
  都能取消；取消会清除悬空 model/approval 投影，不能执行尚未批准的工具，取消后 Conversation 可创建
  新的 Follow-up Run。工具一旦产生 `tool.started` 就必须先写入结果；此时取消会明确返回冲突，避免把
  已发生的副作用变成不可恢复的悬空事实。
- 同进程取消信号与等待 Provider 下一事件并发竞争，可立即关闭静默流；跨进程取消由 EventStore 事实
  传播，在下一 Provider 事件或既有 Provider timeout 边界生效。取消不是删除历史，已产生 delta 保留审计。
- ModelGateway 只允许在尚未交付任何流事件前重试。已经交付 delta 后发生错误不会自动重放前缀，避免
  用户看到重复文本或事件流出现无法辨认的两次尝试。
- 新增 `POST /v1/runs/sse` 标准 SSE；原同步 `POST /v1/runs` 和 NDJSON `/v1/runs/stream` 保持兼容。
  `POST /v1/runs/{run_id}/cancel` 提供持久取消入口。

### 事件、状态与兼容变化

- `AgentEvent` schema version 提升到 5，新增 `message.delta` 与 `run.cancelled`，数据库表结构未变化，
  因而不伪造 Alembic 迁移。v1-v4 事件继续按原语义读取。
- `message.delta.payload` 只包含 delta 与 turn_id，级别固定为 sensitive；`run.cancelled` 只记录
  `requested_by_user` 原因并标为 internal。二者都通过 `parent_event_id` 进入既有因果链。
- completed/failed/cancelled 都是不可追加的终态；paused 仍可通过审批恢复或取消。取消事实允许关闭一个
  尚未产生 result 的 model_call，这是主动取消与崩溃中断的语义区别。

### 可观测性、指标与脱敏

- 取消后的 `agent.run` Span 记录 `agent.run.status=cancelled`；model_call_id 继续关联流式 Provider 调用。
  delta、累计 partial output、Prompt 和取消前正文不进入默认 Trace Attribute。
- 定义 `model_stream_delta_total`、`model_stream_incomplete_total`、`run_cancelled_total`、
  `cancel_effect_latency_ms`、`post_cancel_event_total` 和 `stream_retry_before_first_delta_total`。当前由事件和
  回归测试计算；正式 Metrics exporter 与 SLO 在 1.10。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_streaming_cases.json` 覆盖 delta 顺序、取消安全点和旧 Provider fallback。
成功条件是 delta 可按 sequence 重建最终文本、取消只产生一个终态、取消后的 delta/工具事件为零、旧
Provider 仍能完成。OpenAI/Anthropic fake-wire 契约分别验证 SDK 对象不会进入领域事件。

失败可按 `run_id → model_call_id → message.delta sequence → terminal event` 定位；对 stalled stream，
`run.cancelled.occurred_at` 与最后 delta/Span 结束时间可测取消延迟。模型正文只留在 sensitive AgentEvent，
默认 Trace 和验收脚本不输出正文。

### 明确排除项

- 本切片不包含运行中 steering、WebSocket 双向控制、流式 Follow-up HTTP 入口、retry/undo 或 UI；这些
  进入 1.3b。
- 不在工具执行中强行中断协程或外部进程；工具级取消、进度和可恢复中断进入 1.6。在此之前，已经写入
  `tool.started` 的调用必须正常记录 completed/failed，取消请求返回 409，用户可在工具结束后重试。
- 不实现跨进程主动打断底层 socket；跨进程取消状态立即持久化，但执行协程在下一流事件或 timeout 才
  释放。后续若实测延迟不可接受，再增加数据库通知/worker 控制，不因此引入 Redis。
- 不包含 delta 合并、慢消费者 backpressure、断线续传/`Last-Event-ID`、Token/时间/费用预算或 Tool
  progress；分别留给 API 产品化、1.4 和 1.6。

### 验收证据（2026-09-13）

真实验证：

- DeepSeek `deepseek-v4-pro` 两轮真实 Responses stream 通过；两个 Run 均产生非空 delta，按序拼接与最终
  message 完全一致，连续会话回忆、因果链、敏感分级和 model_call 关联继续通过。脚本只输出布尔结果。
- SQLite 上真实执行流式事件持久化、模型生成态/暂停态取消、重复取消、取消后 Follow-up、静默 Provider
  立即关闭、SSE 和进程重开后的事件重放。

模拟与离线验证：

- 完整常规套件 73 项通过；5 项依赖外部环境的测试跳过。
- 3 个版本化流式 EvalCase 全部通过；OpenAI/Anthropic SDK fake-wire、非流式 Provider fallback、取消
  后零副作用、工具执行中安全拒绝取消、SSE 格式、终态写保护和 Trace 脱敏均有回归。
- Ruff 通过；Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 当前主机没有 Docker Desktop/本地 PostgreSQL。本切片无数据库 schema 迁移，SQLite 与共享
  EventStore 契约已验证；PostgreSQL 跨进程取消延迟仍明确未实测。
- 没有 Anthropic/OpenAI 真实凭据，其 stream 仅完成 fake-wire 验证，不能表述为真实 Provider 通过。
  Sandbox 路径未改，沿用 0B 证据。

## 1.3b-1 下一安全点 Steering 与流式 Follow-up（已完成）

### 功能与原理

- `steer(run_id, input)` 将纠偏作为敏感 `steering.requested` 直接追加到目标 Run，不使用内存消息队列或
  独立会话状态。运行态和审批暂停态都可排队；空输入、未知 Run 和终态 Run 明确拒绝。
- Runtime 只在可重建安全点追加 `steering.applied`：当前模型轮先完整落下
  `model.completed/message.completed/turn.completed`；若工具已经提出，则必须先经过既有 Policy、审批和
  Tool Contract，并写入 `tool.completed/failed`。Steering 不会批准工具、终止已开始副作用或扩大权限。
- 多条 Steering 按 `AgentEvent.sequence` 合并应用一次，每个 request event id 只能应用一次。applied 事件
  只保存 ID、数量和安全点，不复制用户正文；Reducer 依据请求事实把用户消息加入下一次 ModelRequest。
- `run.completed` 与并发 Steering 使用 `expected_sequence` 原子竞争：完成先落盘则 Steering 返回冲突；
  Steering 先落盘则 Runtime 继续新一轮，避免终态遗留未应用纠偏。
- 进程在模型流中断后，恢复路径先以原 model_call_id 写入 interrupted `model.failed`，再重放待处理
  Steering 并创建新的 model_call。Conversation 投影只展示已经 applied 的 Steering，未应用请求仍保留
  在事件时间线中但不会冒充已进入模型上下文的用户消息。
- 新增 CLI `steer`、`POST /v1/runs/{run_id}/steer` 与
  `POST /v1/conversations/{conversation_id}/messages/sse`。后者在返回流前先持久化新 Run 的首事件，因而
  未知会话或并发 Follow-up 能返回明确 HTTP 错误；既有同步 Follow-up、Run SSE 和 NDJSON 保持兼容。

### 事件、状态与兼容变化

- `AgentEvent` schema version 提升到 6，新增 `steering.requested` 和 `steering.applied`；数据库表结构不变，
  不新增无意义迁移，v1-v5 历史事件继续保守读取。
- `steering.requested` 默认 sensitive，正文只存在于事件事实源；`steering.applied` 为 internal，通过
  `request_event_ids` 关联请求。`RunState.pending_steering` 与 Conversation 都是可重建投影。
- 事件不变量拒绝空 Steering、未知或重复 applied ID，以及携带待应用 Steering 的 `run.completed`。
  cancelled/failed 可以保留未应用请求用于审计，恢复和新 Follow-up 不会暗中采用它们。

### 可观测性、指标与脱敏

- 新增 `agent.steering.request` Span，只记录 run_id、request event id、请求时状态和 operation；`agent.run`
  记录本次推进实际应用的 Steering 数量。Steering 正文、Prompt、摘要和模型输出均不进入 Trace Attribute。
- 定义 `steering_requested_total`、`steering_applied_total`、`steering_rejected_total`、
  `steering_queue_latency_ms`、`steering_pending_count` 和 `follow_up_sse_started_total`。当前由事件序列和
  回归测试计算；正式 Metrics exporter、告警和 SLO 仍在 1.10。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_steering_cases.json` 覆盖模型流中纠偏、多个请求顺序应用和中断恢复。
成功条件是当前模型轮先闭合、request/applied ID 精确配对、每条纠偏只进入一次下一轮上下文、工具结果
先于 applied、审批不被自动通过、终态无 pending Steering，且 SQLite 重开后仍得到相同投影。

失败可按 `run_id → steering.requested.id → 前一 model_call/tool_call → steering.applied → 下一
model_call_id` 定位；若完成竞争异常，可比较 requested 与 `run.completed` 的 sequence。复现只需要导入该
Run 的 AgentEvent，不依赖 Trace、进程内队列或 Provider SDK 对象。

### 明确排除项

- 本切片不实现 WebSocket 双向通道、当前 Provider 调用的抢占式重启、retry/undo 或会话内模型切换；这些
  进入 1.3b-2，并继续按独立语义和验收证据拆分。
- Steering 不等同于审批决定或取消：等待审批时只排队，必须显式 approve/deny；已开始工具先完成并记录
  结果。工具级可取消执行仍属于 1.6。
- 不加入独立消息队列、Redis、worker 唤醒或第二事实源。没有活跃执行协程时，请求依靠现有 recover
  入口继续；跨进程实时 worker 通知只有出现真实调度需求后才考虑。
- Follow-up SSE 暂不包含断线续传、慢消费者 backpressure、WebSocket 或 UI；API 兼容、认证和完整客户端
  产品化仍在 1.9。

### 验收证据（2026-09-13）

真实验证：

- DeepSeek `deepseek-v4-pro` 真实 Responses stream 在首个 delta 后收到 Steering；当前模型轮完整落盘，
  `steering.applied` 精确引用请求，第二个 model_call 按纠偏得到预登记结果。脚本仅输出状态和布尔值。
- 同一脚本中的两轮连续会话、SQLite 进程重开、上下文回忆、流式文本重建、因果链、敏感分级和
  model_call 关联继续全部通过。
- SQLite 真实执行 pending Steering 持久化、关闭连接、重新打开数据库、标记中断 model_call、应用纠偏
  并完成新模型轮；Follow-up SSE 也通过真实 ASGI/SQLite 集成路径。

模拟与离线验证：

- 完整常规套件 88 项通过；5 项依赖外部环境的测试跳过。
- 3 个版本化 Steering EvalCase 全部通过；多个请求排序、完成竞争不变量、Conversation 投影、审批隔离、
  工具安全点、REST/SSE/CLI 边界、Trace ID/计数与正文脱敏均有自动回归。
- Ruff 通过；Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 当前主机没有 Docker Desktop/本地 PostgreSQL；PostgreSQL 多进程 Steering 竞争与通知延迟明确未实测，
  0B 的 PostgreSQL 恢复结果仅沿用，不作为本切片新证据。
- 没有 Anthropic/OpenAI 真实凭据；本轮真实 Provider 只验证 DeepSeek。Provider adapter 和 Sandbox 均未
  改变，沿用 1.3a fake-wire 与 0B Sandbox 证据。

## 1.3b-2a 保守 Retry 与上下文 Undo（已完成）

### 功能与原理

- `retry(run_id)` 只接受 Conversation 最新的终态 Run，以相同原始输入、模型和指令创建新的独立子 Run。
  重试不是恢复或覆盖旧 Run；旧输出不进入新的 ModelRequest，新的模型调用和结果拥有独立事件及
  `model_call_id`，原 Run 保持不可变。
- `undo(conversation_id)` 追加一个无模型调用的控制 Run，标记当前最新、尚未撤销的业务 Run 不再进入
  后续 Conversation 上下文。目标 Run 和正文事件仍完整保留并可审计；Conversation projection 现场重放
  `conversation.undo_applied` 后决定哪些消息可见，因此没有建立可漂移的第二事实源。
- Retry 或 Undo 的目标一旦产生 `tool.started` 就拒绝操作，避免把“上下文撤销”误报为文件、命令或外部
  系统回滚，也避免重试重复副作用。发生过 Steering 的 Run 也拒绝同输入 Retry，因为其实际输入已经改变；
  用户应创建明确的 Follow-up。工具级补偿仍留在 1.6。
- 新增 CLI `retry`/`undo`、`POST /v1/runs/{run_id}/retry` 和
  `POST /v1/conversations/{conversation_id}/undo`；同步服务、HTTP 和投影均调用同一 Runtime 端口。

### 事件、状态与兼容变化

- `AgentEvent` schema version 提升到 7，新增 internal 事件 `run.retry_started` 与
  `conversation.undo_applied`。数据库表结构未变化，v1-v6 事件继续读取，因此没有伪造 Alembic 迁移。
- Retry 的 `run.started` 声明 `operation=retry` 和 `retry_of_run_id`，随后
  `run.retry_started.source_run_id` 必须精确匹配；Undo 控制 Run 同理声明 `undo_of_run_id`，并以
  `conversation.undo_applied.target_run_id` 配对。Run 与 Conversation 不变量拒绝来源不匹配、非祖先目标、
  重复撤销及工具已开始的目标。
- `RunState`/`ConversationProjection` 增加 operation、retry/undo 关联和 `undone_run_ids`，全部由事件重建。
  Undo 控制 Run 不产生用户消息；被撤销 Run 仍出现在 `runs` 证据列表，只从后续 `messages` 上下文排除。

### 可观测性、指标与脱敏

- Retry 继续使用 `agent.run` Span，并只增加 `agent.retry.source_run.id`；Undo 使用
  `agent.conversation.undo`，只记录 run/conversation/target ID 和 operation。原始输入、指令、模型输出和
  Undo 目标正文都不进入 Trace Attribute。
- 定义 `run_retry_started_total`、`run_retry_rejected_total`、`conversation_undo_applied_total`、
  `conversation_undo_rejected_total` 和 `post_control_tool_repeat_total`（目标为 0）。当前由事件、Trace
  内存导出和回归测试计算；正式 Metrics exporter 与 SLO 仍在 1.10。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_retry_undo_cases.json` 覆盖同输入重试隔离、append-only 上下文撤销和
副作用边界。成功条件是新 Run 与来源因果链接完整、配置相同而 model_call 不同、来源旧回答不进入重试
上下文、撤销后目标事件完全不变且未来上下文不含目标消息，以及工具开始后两个控制操作都拒绝且不再次
调用工具。

失败可按 `conversation_id → source/target run_id → run.retry_started 或 conversation.undo_applied → 新
model_call_id` 定位。只需导入 Conversation 的 AgentEvent 即可重建目标是否被撤销和重试实际采用的上下文；
不依赖进程内栈、Trace 或数据库投影表。

### 明确排除项

- Undo 不是数据库、文件、命令或外部 API 的事务回滚，也不删除聊天历史；工具补偿、Artifact 版本恢复和
  可逆副作用策略进入 1.6/1.8。
- 不允许对非最新 Run 建分支重试，不允许重试已 Steering 的 changed-input Run，也不在本切片实现 retry
  次数、Token、费用或时间预算；预算和 attempt 统计分别进入 1.4 与 1.11。
- 本切片不实现 WebSocket、断线续传、会话内模型切换或 Web UI；它们继续进入 1.3b-2b/1.9。

### 验收证据（2026-09-13）

真实验证：

- DeepSeek `deepseek-v4-pro` 真实连续会话中，对最新 Run 执行同输入 Retry，得到预登记结果；Retry 使用
  新 run/model_call ID、保持来源配置与因果链接。随后 Undo 精确排除 Retry 消息，来源事件前后完全一致。
  同一脚本中的两轮回忆、流式文本、Steering、安全点、敏感分级与关联验证继续全部通过，且脚本只输出
  状态和布尔值。
- SQLite 真实执行 start → 关闭连接 → retry → 关闭连接 → undo → 关闭连接 → follow-up，重开后上下文
  只包含未撤销消息，原 Run 与 Retry Run 事件均未改写。REST/CLI 入口也经过真实 ASGI/SQLite 路径。

模拟与离线验证：

- 完整常规套件 100 项通过；5 项依赖显式外部环境的测试跳过。
- 3 个版本化 Retry/Undo EvalCase 全部通过；事件配对与祖先不变量、工具副作用拒绝、上下文选择、
  Conversation 投影、REST/CLI 和 Trace 脱敏均有自动回归。
- Ruff 通过；Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 当前主机没有 Docker Desktop/本地 PostgreSQL；本切片无数据库 schema 迁移，SQLite 跨连接恢复已实测，
  PostgreSQL 多进程 Retry/Undo 竞争明确未实测，0B PostgreSQL 结果仅沿用。
- 没有 Anthropic/OpenAI 真实凭据；本轮真实 Provider 只验证 DeepSeek。Provider adapter、Sandbox 与工具
  执行路径均未改变，分别沿用 1.3a fake-wire 和 0B/1.3b-1 证据。

## 1.3b-2b 双向通道与会话内模型切换（已完成）

### 功能与原理

- 新增 `/v1/ws`，同一连接既接收 `start/follow_up/resume/recover/retry/undo` 流式操作，也可在模型事件
  仍在输出时并发接收 `steer/cancel`。服务端逐条返回既有 AgentEvent，并以客户端 `request_id` 关联
  `event/operation.completed/error` 传输帧；传输层不复制 Runtime 状态或发明第二套领域事件。
- 每条连接只允许一个会产生连续事件的主操作，Steering/Cancel 仍可并发进入；重复 request ID、第二个
  主操作和无效字段得到稳定错误码。断开连接只停止该连接的后台发送任务，不伪造 `run.cancelled`；已经
  落下的 AgentEvent 仍可查询，Provider 不完整结束则由既有 model/run failed 语义记录。
- 会话内模型切换通过 `start` 或 `follow_up` 命令的显式 `model` 完成，只影响新创建的 Run。选择结果继续
  写入该 Run 的 `run.started`，旧 Run 的模型、输出和事件不变；不存在可漂移的“当前会话模型”旁路字段。
- WebSocket 只位于 FastAPI adapter；Runtime/Application 端口、Provider SDK 和核心模型均不依赖 FastAPI
  或 WebSocket 类型。HTTP、SSE、CLI 与 WebSocket 共享唯一 composition root 和同一 Runtime。

### 事件、状态与兼容变化

- 本切片不新增 AgentEvent 类型，也不提升 schema version；WebSocket 完整复用 schema v7 的
  `run.started`、模型/消息 delta、Steering、Cancel、Retry、Undo、审批和终态事件。传输帧不是事实源，
  断线后以 EventStore 中的 AgentEvent 为准。
- 模型切换无需 `model.switched` 事件：新 Run 的 `run.started.payload.model` 已是精确事实。为旧 Run 追加
  switch 事件会破坏终态不可追加约束，也会错误暗示历史调用被改变。
- `ApplicationComponents` 公开项目自有 Observability 端口供 API adapter 使用，仍不暴露 OpenTelemetry 类型；
  组合根只构造一个观测实例供 Runtime 与传输边界共享。

### 可观测性、指标与脱敏

- 新增 `agent.websocket.command` Span，记录 operation，并在已知时记录 run/conversation ID；底层 run/model/
  steering Span 保持父子关联。request ID、输入、指令、摘要、delta、模型输出和异常正文不进入 Trace。
- 定义 `websocket_command_total`、`websocket_command_rejected_total`、`websocket_active_operations`、
  `websocket_disconnect_total`、`websocket_event_delivery_total` 和 `conversation_model_switch_total`。当前由
  传输帧、事件与 Trace 测试计算；正式 Metrics exporter、连接面板与 SLO 留在 1.10。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_websocket_cases.json` 覆盖事件信封、控制命令往返和新 Run 模型切换。
成功条件是每个操作都有 request ID 关联的完整事件序列和完成帧，Retry/Undo 经 WebSocket 后能由普通
Conversation API 重建，Follow-up 使用显式新模型而来源 Run 保留旧模型。集成测试另覆盖模型 delta 期间
Steering、无效命令脱敏和断连边界。

传输失败先按 `request_id → operation → run_id/conversation_id → AgentEvent.sequence` 定位；如果完成帧
丢失，客户端必须以 Run/Conversation 查询结果为准，不能自行推断成功或重放副作用。服务端内部错误帧
不含异常正文，详细复现使用事件序列、既有 model_call/tool_call ID 和脱敏 Trace。

### 明确排除项

- 不实现 WebSocket 断线续传、`Last-Event-ID`、跨实例连接迁移、慢消费者背压/缓冲上限、认证或 Web UI；
  这些属于 1.9。当前断线不自动 Cancel，用户必须发显式 cancel 命令。
- 不允许在正在执行的 Run 中热替换 Provider/model；显式模型选择只适用于新 start/follow-up Run。智能
  路由、fallback、预算和 Provider 能力展示进入 1.4。
- 不引入 Redis Pub/Sub、消息代理、Worker 或 WebSocket 专用事件表。跨进程实时唤醒仍依赖未来真实调度
  需求；现阶段 EventStore 保持唯一事实源。

### 验收证据（2026-09-13）

真实验证：

- DeepSeek `deepseek-v4-pro` 经真实 FastAPI WebSocket/SQLite 路径完成预登记文本任务，连接收到
  `run.started`、真实 `message.delta`、完整终态事件和 `operation.completed`；脚本只输出状态和布尔值。
- 同一真实脚本中的连续会话、Steering、Retry/Undo、上下文回忆、因果链、model_call 关联和敏感分级
  继续全部通过。

模拟与离线验证：

- 完整常规套件 105 项通过；5 项依赖显式外部环境的测试跳过。
- 3 个版本化 WebSocket EvalCase 全部通过；真实 ASGI/SQLite 验证事件帧、Retry/Undo 控制往返和模型
  切换，慢流模拟验证同连接中途 Steering，断连和错误帧验证无伪取消及正文不回显。
- `agent.websocket.command` Span 的 operation/run/conversation 关联和正文脱敏通过内存 exporter 验证。
  Ruff 通过；Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 当前主机没有 Docker Desktop/本地 PostgreSQL；本切片无 schema 迁移，SQLite/ASGI 已实测，跨进程
  WebSocket worker 通知和 PostgreSQL 连接竞争明确未实测。
- 没有 Anthropic/OpenAI 真实凭据；WebSocket 真实 Provider 只验证 DeepSeek，其他 Provider 的流式
  adapter 继续沿用 1.3a fake-wire 证据。Sandbox 与 Tool Contract 未改变，沿用既有安全验证。

## 1.4a 可复现的模型能力声明（已完成）

### 功能与原理

- 新增 Provider 无关的 `ModelProviderCapabilities`，只表达当前 adapter 已实现的 `streaming/tool_calling/
  reasoning_effort/prompt_caching`，不根据模型名称、Prompt 或厂商营销材料猜测。Demo、DeepSeek 和
  Anthropic adapter 当前明确声明前两项；OpenAI adapter 在 1.4b-2 实现 reasoning effort 转换后声明
  前三项；尚未实现的 prompt cache 控制保持 false。
- `CapabilityAwareModelProvider` 是可选端口。`ModelGateway` 透传显式声明；旧自定义 Provider 不必修改，
  只对可通过协议结构检测的 streaming 标 true，其余未知能力保守为 false。
- 每个执行模型的新 Run 在 `run.started.model_capabilities` 保存当次声明快照。后续部署即使改变 adapter
  能力，也只影响新 Run，历史 Run/Conversation 投影继续展示原快照。Retry 记录本次重新执行时的能力，
  Undo 控制 Run 不伪造模型能力。
- 新增 `GET /v1/capabilities` 与 CLI `capabilities`，展示组合根当前 Provider、默认模型和能力。领域层不
  引用 FastAPI、Typer、SDK 或 OpenTelemetry 类型。

### 事件、状态与兼容变化

- AgentEvent schema version 提升到 8；没有新增事件类型，只扩展 `run.started` 的可选能力快照。v1-v7
  历史事件读取时该字段为 unknown/None，不倒填当前能力，避免把今天的 adapter 状态伪造成历史事实。
- `RunState` 与 `ConversationRunProjection` 增加可选 `model_capabilities`，均由原始首事件重建；没有新增能力投影表
  或可写“当前能力”状态。
- 能力声明当前只用于展示、审计和后续选择输入，不授予工具、网络、文件或审批权限。模型/Payload 声称
  的能力不能覆盖 adapter 声明，更不能扩大 Policy 和 Sandbox 权限。

### 可观测性、指标与脱敏

- `agent.run` Span 增加四个布尔 capability attribute；能力来自该 Run 的历史快照，恢复时不会采用新的
  全局值。Provider 名和模型名继续使用已有白名单；Prompt、密钥、正文和 SDK metadata 不进入 Trace。
- 定义 `model_capability_declared_total`、`model_capability_unknown_total`、
  `model_capability_snapshot_missing_total` 和 `model_capability_mismatch_total`。当前由事件、adapter contract
  和 Trace 测试计算；1.4c 才把能力用于路由拒绝/选择，1.10 提供正式 exporter。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_model_capability_cases.json` 覆盖显式声明、逐 Run 快照和旧 Provider 保守
兼容。成功条件是公开视图只展示已实现能力，未实现 reasoning/cache 为 false，声明变化不改写旧 Run，
旧 Provider 仍能运行且未知能力不被乐观开启。

失败可按 `run_id → run.started.schema_version/model/provider/model_capabilities → agent.run capability attributes`
定位。声明与真实 adapter 行为冲突时，使用对应 Provider contract/fake-wire 或真实任务复现；不能通过修改
历史事件“修正”旧记录。

### 明确排除项

- 本切片不声称具体模型的上下文窗口、价格、地区可用性或厂商侧动态能力；这些需要版本化模型目录和
  真实来源，进入 1.4c，不能用硬编码猜测冒充。
- 不实现 reasoning budget 参数、Prompt cache 控制、Token/时间/费用上限、健康探测、智能路由或跨
  Provider fallback；它们分别进入 1.4b/1.4c。
- 能力声明不替代 Tool Registry/Contract；模型支持 tool calling 只说明 adapter 能传输调用，不代表任一
  工具已注册、获批或可绕过 Sandbox。

### 验收证据（2026-09-13）

真实验证：

- DeepSeek `deepseek-v4-pro` 真实 REST capability 视图与 WebSocket `run.started` 快照一致；声明的真实
  streaming 在同一任务中产生 delta，tool calling 沿用 Phase 0B 真实工具任务证据。未实现的 reasoning/
  prompt caching 保持 false。脚本只输出布尔状态。
- 同一真实脚本中的连续会话、Steering、Retry/Undo、WebSocket、因果链、敏感分级与 model_call 关联继续
  全部通过。

模拟与离线验证：

- 完整常规套件 110 项通过；5 项依赖显式外部环境的测试跳过。
- 3 个版本化能力 EvalCase 全部通过；显式/旧 Provider、Gateway 透传、逐 Run/Conversation 投影、
  REST/CLI、OpenAI/Anthropic adapter 声明和 Trace 白名单均有回归。
- Ruff 通过；Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 当前主机没有 Docker Desktop/本地 PostgreSQL；本切片无表结构迁移，能力快照随既有 JSON AgentEvent
  存储，SQLite 已覆盖。PostgreSQL 沿用 0B EventStore 证据。
- 没有 Anthropic/OpenAI 真实凭据，其声明通过 adapter fake-wire 与契约验证，不能表述为真实 Provider
  通过。第二、第三真实 Provider 风险维持既有接受结论。

## 1.4b-1 可重建的 Turn/Token 预算（已完成）

### 功能与原理

- 新增 `RunBudget(max_turns/max_total_tokens/max_output_tokens_per_call)`。每个 start/follow-up Run 把预算
  写入 `run.started`；Retry 继承来源预算，即使新进程默认配置改变也不会悄悄放宽同输入重试。REST、
  NDJSON、SSE、WebSocket 和 CLI 均可传入预算，未传时使用组合根 Settings。
- 模型调用前用既有 `TokenEstimator` 估算本次输入：若累计实际 usage 加估算输入已无至少一个输出 Token
  的空间，在调用 Provider 前停止；否则把剩余空间与 per-call 上限的较小值写入
  `ModelRequest.max_output_tokens`。这是一条保守的编排边界，不把启发式估算冒充厂商计费 tokenizer。
- 每个 `model.completed.usage` 累加到 `RunState.usage`。若 Provider 忽略输出上限或真实 usage 超过总预算，
  Runtime 保存 model.completed 证据后直接进入预算终态，不产生 `message.completed/run.completed`，避免把
  超限输出标成成功交付。
- Turn 上限纳入同一预算语义。预算只在模型调用安全点检查；若模型已提出工具调用，既有 Policy、审批、
  Sandbox 和 Tool Contract 先让 `tool.started` 得到 completed/failed，再在下一模型调用前停止，不悬空
  已开始副作用。

### 事件、状态与兼容变化

- AgentEvent schema version 提升到 9，新增 internal 终态 `run.budget_exhausted`，payload 只含受支持的
  dimension、正 limit、非负 observed 和可选 estimated_next_input。它本身就是单一失败终态，不再追加
  第二个 `run.failed`，消除两条终态之间崩溃后可能继续执行的窗口。
- EventStore 与不变量把预算事件视为不可追加终态，并拒绝未知维度、非法数字、悬空 model call/approval
  或终态后事件。Reducer 将其投影为 `RunStatus.FAILED` 与稳定错误；失败后仍可 Follow-up 或保守 Retry。
- `RunState` 增加预算快照和累计 TokenUsage，`ConversationRunProjection` 展示预算；它们全由 AgentEvent 重建，
  没有独立计数器或预算表。v1-v8 历史 Run 保持 budget=None，恢复时只沿用旧有 max-turn 行为。

### 可观测性、指标与脱敏

- `agent.run` Span 在预算停止时记录 `agent.budget.dimension/limit/observed` 和 failed 状态；模型 Span 继续
  记录 Provider 返回的 input/output usage。估算输入数量可留在 internal 事件，但 Prompt、上下文、摘要、
  delta 和超限正文不进入 Trace Attribute。
- 定义 `run_budget_exhausted_total{dimension}`、`model_output_cap_applied_total`、
  `model_budget_preflight_rejected_total`、`model_budget_postflight_overrun_total` 和
  `post_budget_model_call_total`（目标为 0）。正式 Metrics exporter 与 SLO 仍在 1.10。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_token_budget_cases.json` 覆盖调用前拒绝、输出上限/Provider overrun 和工具
安全点。成功条件是放不下输入时 Provider 调用数为零，输出 cap 确实到达 ModelRequest，超限响应没有完成
助手消息，已开始工具先闭合且之后不再调用模型，预算终态可经 SQLite 重开得到相同状态和后续上下文。

失败可按 `run_id → run.started.budget → model.started.max_output_tokens → model.completed.usage →
run.budget_exhausted` 定位。预检争议同时查看 internal 的 estimated_next_input；计费差异必须以 Provider
usage 为后验事实，不能修改历史估算或把超限 Run 改成 completed。

### 明确排除项

- 启发式 TokenEstimator 不是精确 tokenizer，无法保证 Provider 实际 input billing 在调用前绝不越界；
  本切片通过保守预留与后验终态明确该误差。Provider 若忽略输出参数也只能后验发现，相关响应不算成功。
- 不实现 wall-time、费用和 reasoning budget，也不实现重复工具/模型调用的无进展检测；这些进入 1.4b-2。
- 不为价格、context window 或模型能力硬编码易过期数据；成本目录、健康路由与跨 Provider fallback 仍在
  1.4c。预算不会批准工具或扩大权限。

### 验收证据（2026-09-13）

真实验证：

- DeepSeek `deepseek-v4-pro` 经 WebSocket/SQLite 接收 max_turns=2、max_total_tokens=10000 和 per-call
  output=32；`run.started` 快照、`model.started.max_output_tokens`、真实 usage 和 completed 终态全部满足
  预登记条件。脚本只输出状态、预算检查布尔值和既有非敏感计数。
- 同一真实脚本的连续会话、Steering、Retry/Undo、能力快照、因果链和脱敏回归继续通过。首次精确文本
  断言波动后，以布尔诊断确认预算链路无结构失败并再次运行通过；未把失败尝试删除或冒充成功。

模拟与离线验证：

- 完整常规套件 125 项通过；5 项依赖显式外部环境的测试跳过。
- 3 个版本化 Token budget EvalCase 全部通过；Provider 前零调用、输出 cap、overrun、工具安全点、Retry
  预算继承、事件不变量、内存/SQLite store 终态、SQLite 重开、API/CLI 与 Trace 脱敏均有回归。
- Ruff 通过；Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 当前主机没有 Docker Desktop/本地 PostgreSQL；本切片无表结构迁移，SQLite 跨连接恢复和 EventStore
  共用契约已验证，PostgreSQL 预算终态并发写明确未实测。
- 没有 Anthropic/OpenAI 真实凭据；它们的 max-output wire 参数沿用 adapter fake-wire 测试，本轮真实
  Provider 只验证 DeepSeek。工具安全点为内存/SQLite 模拟，Sandbox 实现未改并沿用既有证据。

## 1.4b-2 时间/费用/Reasoning 预算与无进展停止（已完成）

### 功能与原理

- `RunBudget` 增加 wall-time、费用、推理强度和连续相同工具调用上限。Runtime 在新 Run 创建时把相对
  wall-time 物化为带时区的绝对 `deadline_at` 并写入 `run.started`；恢复沿用原截止时间，Follow-up 和
  Retry 是新 Run，获得新的截止时间。到期时可取消尚未完成的模型生成，但已写入 `tool.started` 的工具
  会先落盘 completed/failed，再在下一安全点停止；等待审批期间到期后即使用户点击批准，也只会以
  deadline 原因闭合审批，不启动新的工具副作用。
- 费用治理只接受调用方显式提供的 `ModelPricing(version/input/output USD per 1M tokens)`，不在源码中硬编码
  可能过期的厂商价格。调用前用启发式输入估算和剩余额度推导可负担输出 cap；调用后按 Provider 的
  `model.completed.usage` 与该 Run 的费率快照累加 `RunState.estimated_cost_usd`。这是治理估算，不冒充
  Provider 账单。
- `reasoning_effort` 只有在 adapter 的能力快照为 true 时才进入 `ModelRequest`。OpenAI adapter 将其转换为
  Responses API reasoning 参数；DeepSeek、Anthropic、Demo 当前保守拒绝。拒绝发生在 turn/model started
  和 Provider 调用之前，不能靠 Prompt 声称能力绕过。
- 无进展保护当前采用最小、可解释规则：若模型连续三次（可配置 2–20）提出名称和结构化参数完全相同的
  单一工具调用，第三次在 `tool.started` 之前停止。call_id 不参与签名，避免模型只换 ID 绕过；已开始
  工具恢复优先于该检查，继续沿用幂等/防重语义。

### 事件、状态与兼容变化

- AgentEvent schema version 提升到 10；没有增加第二种终态，继续扩展既有 internal
  `run.budget_exhausted` 的 dimension 为 `wall_time_seconds/cost_usd/reasoning_capability/
  repeated_tool_calls`。limit/observed 支持有限非负小数，以表达时间和费用；不变量拒绝 NaN、无穷、
  未知维度、悬空模型调用和终态后追加。
- `run.started.budget` 保存 deadline、版本费率、费用上限、reasoning 和重复调用阈值；
  `model.started` 保存 reasoning 与最终输出 cap，`model.completed` 保存字符串形式的本次估算费用。
  Reducer 从这些原始事实重建累计费用，没有费用表、内存计时器或 Provider 远端会话成为第二事实源。
- 模型因 deadline 中断时先以同一 `model_call_id` 写 `model.failed(category=budget_exhausted)`，再写单一
  预算终态，保证恢复和诊断不会留下活动模型关联。Prompt、摘要和工具结果均不能修改预算或权限。

### 可观测性、指标与脱敏

- `agent.model.generate` 增加白名单属性 `gen_ai.request.reasoning_effort` 与
  `gen_ai.usage.cost_usd`；`agent.run` 继续记录预算 dimension/limit/observed。费率版本保留在 internal
  AgentEvent，不进入低基数 Trace；Prompt、正文、工具参数、错误正文和密钥仍不采集。
- 定义 `run_wall_time_exhausted_total`、`run_cost_budget_exhausted_total`、
  `reasoning_capability_rejected_total`、`repeated_tool_call_stopped_total`、
  `model_generation_deadline_seconds` 和 `estimated_model_cost_usd`。本切片由事件与内存 exporter 计算，
  正式 Metrics exporter、聚合窗口和 SLO 在 1.10。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_runtime_budget_cases.json` 覆盖模型 deadline、版本费率/输出 cap、不支持
reasoning 的调用前拒绝和连续工具调用停止。成功条件是模型超时关联完整、已开始工具不被取消、费用按
usage 重建、unsupported Provider 调用数为零、第三个相同工具副作用不开始；SQLite 重开后仍按原 deadline
停止，REST/WebSocket/CLI 合并预算时不放宽组合根默认限制。

失败可按 `run_id → run.started.budget/deadline/pricing → turn.started → model.started(reasoning/cap) →
model.completed.usage/estimated_cost_usd 或 model.failed → tool.started/result → run.budget_exhausted` 复现。
时间问题比较事件时间和 deadline；费用争议必须同时保留费率版本、估算器输入与真实 usage；重复调用按
忽略 call_id 的名称/参数签名重放，不能只看最终错误字符串。

### 明确排除项

- 价格不会自动抓取或声称实时准确；模型目录、健康/成本路由、跨 Provider fallback 和 prompt cache 选择
  属于 1.4c。实际账单对账、币种转换、折扣、缓存 Token 单价和税费也不在本切片。
- 当前无进展只识别连续完全相同的单工具调用，不猜测语义相似、参数振荡或文本“思考是否有进展”；更
  复杂策略必须先有真实失败样本，不能用不透明启发式误杀任务。
- wall-time 不强杀已开始工具，也不突破 Tool Contract、Policy、审批、Sandbox、幂等与恢复；若需要工具
  自身超时和取消契约，在 1.6 明确定义。预算终态不是成功，且不能授予额外权限。

### 验收证据（2026-09-14）

真实验证：

- DeepSeek `deepseek-v4-pro` 经真实 FastAPI WebSocket/SQLite 路径，以显式
  `phase1-verification-v1` 测试费率运行；版本费率和 deadline 在 `run.started` 快照，输出 cap=128 到达
  Provider，真实 `model.completed.usage` 生成非零费用估算并完成预登记精确输出。测试费率只验证计算
  链路，不代表 DeepSeek 实际价格。
- 同一真实组合根确认 DeepSeek reasoning capability=false，携带 `reasoning_effort=high` 的独立 Run 在
  Provider 前以 `reasoning_capability` 终止；连续会话、上下文回忆、Steering、Retry/Undo、能力快照、
  WebSocket、因果链、关联 ID 与敏感分级继续全部通过。脚本只输出事件类型、分类和布尔/数值证据。

模拟与离线验证：

- 4 个版本化 Runtime budget EvalCase 全部通过；deadline 中断、工具越过 deadline 后安全闭合、过期
  审批无法启动新副作用、费用
  pre/postflight、OpenAI reasoning wire、unsupported preflight、重复第三次工具调用阻断、事件不变量、
  Settings/API/CLI、SQLite 重开与 Trace 脱敏均有回归。
- 完整常规套件 142 项通过；5 项依赖显式外部环境的测试跳过。Ruff（含 format check）通过；
  Pyright strict 为 0 error、0 warning。

跳过或沿用证据：

- 当前主机没有 Docker Desktop/本地 PostgreSQL；本切片不改 schema，SQLite 跨连接 deadline 恢复和
  共用 EventStore 契约已验证。PostgreSQL 同进程/跨进程预算竞争与容器工具跨 deadline 明确未实测。
- 没有 OpenAI/Anthropic 真实凭据；OpenAI reasoning 参数通过 fake-wire，Anthropic 保守拒绝。真实费用
  链路只验证 DeepSeek usage 乘显式测试费率，未做账单对账。复杂语义无进展检测不适用。

## 1.4c 健康、成本路由与受控 Fallback（已完成）

### 功能与原理

- 新增显式 `ModelRoute` 目录项，包含 route/catalog ID、Provider、模型、adapter 已实现能力、版本费率、
  最大任务难度和稳定优先级，不含凭据。`model_routes` 为空时完全沿用原单 Provider Gateway；显式配置时
  唯一组合根为每个候选构造既有 Gateway，再组合 `RoutedModelProvider`，没有第二套 Runtime。
- `model=auto` 时，Router 先按模型约束、任务难度、reasoning/prompt-cache 能力、健康熔断和剩余费用过滤，
  再按可计算的最小估算成本、优先级和 route ID 确定顺序。任务难度可由 Run 明确指定；未指定时只用
  版本化的简单规则（输入估算与 reasoning 强度）推导，不让 Prompt 自称“复杂”来扩大权限。
- 每个候选仍先使用 Phase 0B Gateway 完成单 Provider 超时、限流与重试。只有最终错误可重试且尚未交付
  任何文本 delta 时，Router 才尝试下一候选；invalid request、权限/认证类不可重试错误以及已交付正文
  后的失败都不 fallback，防止重复前缀、重复工具语义和掩盖配置错误。
- 可重试失败达到阈值后打开有界冷却熔断，后续选择临时跳过该路线；成功会清零本进程健康状态。健康
  状态只是可丢弃运行观测，实际选择/fallback 均写 AgentEvent。最终 usage 按最终路线的版本费率计算，
  不会在 fallback 后误用初始候选或全局保守费率。
- prompt cache 是显式 capability/约束：目录和能力 API 可展示；若 Run 要求但组合候选均未实现，会在
  Provider 前停止。当前三个已接入的非 OpenAI 路径均不伪称已实现缓存控制。

### 事件、状态与兼容变化

- AgentEvent schema version 提升到 11，新增 internal `model.route_selected` 和 `model.fallback`。两者必须
  位于活动 model call 内并复用同一 `model_call_id`；首选只能有一次，fallback 必须在首选之后。payload
  保存 route/catalog/provider/model、能力、费率版本、估算成本、任务难度和失败分类，不保存 Prompt、
  凭据或完整异常。
- `model.completed.provider_metadata.routing` 保存最终 route、catalog、Provider、模型、fallback 次数和费率
  版本；`RunState/ConversationRunProjection` 从原始事件投影当前 route 与 fallback 数量。目录、熔断内存和 API 视图
  都不能替代 AgentEvent，也不能反向改写历史选择。
- Run 预算增加可选 `task_difficulty/require_prompt_caching`；REST/WebSocket 的独立输入模型允许只覆盖一个
  字段，在与 Settings 合并后才执行完整费用约束验证。CLI 提供相同开关。路由只改变模型调用目标，不
  改变 Tool Contract、Policy、审批、Sandbox、幂等键或权限。

### 可观测性、指标与脱敏

- `agent.model.generate` 增加 `agent.model.route.id/provider/catalog_version/fallback_count` 白名单属性；模型
  Span 最终反映实际路线。已有 Provider/model、usage、费用和错误类型继续保留，Prompt、响应、工具参数、
  SDK 异常正文、密钥和高基数健康历史均不进入 Trace。
- 定义 `model_route_selected_total{route_id}`、`model_fallback_total{from,to,category}`、
  `model_route_unhealthy_total{route_id}`、`model_route_no_candidate_total{reason}` 和
  `model_route_estimated_cost_usd`。本切片通过事件和内存 exporter 计算；1.10 再提供正式 Metrics、窗口与
  面板。route/catalog ID 必须来自受控配置，避免用户正文形成高基数维度。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_model_routing_cases.json` 覆盖成本/能力/难度选择、首字节前 fallback、
首个 delta 后禁止 fallback 和健康熔断。成功条件是最便宜的合格健康路线被选中，fallback 有完整分类与
最终路线证据，正文交付后 backup 调用数为零，达到阈值后下一次选择跳过故障路线；组合根/API 和 Route
Trace 另有集成回归。

失败可按 `run_id → run.started(model/budget/capabilities) → model.started → model.route_selected →
model.fallback* → model.completed.provider_metadata.routing 或 model.failed` 重放。没有候选时核对目录版本、
任务难度、要求能力、剩余预算与健康时钟；重复输出问题核对首个 delta 是否早于失败。完整错误正文仍只
留在敏感事件，不复制到 Trace 或选择 payload。

### 明确排除项

- 不自动抓取厂商价格、模型清单或营销能力，也不把测试费率称作实际账单；目录由部署方显式版本化。
  实时价格同步、折扣/缓存计费和账单对账需要真实来源后再建设。
- 熔断状态当前是单进程有界缓存，不新增 Redis 或分布式协调；跨进程仍以各 Run 的 route/fallback 事件
  审计。Phase 3 worker 出现前不提前建设全局健康服务。
- 当前没有 OpenAI/Anthropic 真实凭据，不能声称真实跨 Provider fallback；该路径由独立 fake Provider
  契约、流式边界、组合根和 Eval 验证。OpenAI adapter reasoning wire 有 fake-wire 证据，prompt cache
  仍未实现，不会乐观开启。

### 验收证据（2026-09-14）

真实验证：

- DeepSeek `deepseek-v4-pro` 通过真实版本化单候选目录、组合根、FastAPI WebSocket 与 SQLite 执行；
  `model.route_selected(route=deepseek-primary,catalog=phase1-catalog-v1)` 与 model started/completed 共享关联
  ID，真实 delta、usage、测试费率成本和精确输出全部通过。测试费率只证明路由/计算链路。
- 同一脚本的连续会话、Steering、Retry/Undo、reasoning preflight、能力快照、因果链和敏感分级继续通过；
  输出只含事件类型、稳定 ID/分类和布尔/数值证据，不输出 Prompt、异常正文或密钥。

模拟与离线验证：

- 4 个版本化路由 EvalCase 全部通过；成本/能力/难度过滤、prompt cache 约束、首字节前跨 Provider
  fallback、delta 后禁止 fallback、熔断/冷却、最终路线费率、事件不变量、投影、REST/WebSocket/CLI
  合并、组合根和 Trace 脱敏均有回归。
- 完整常规套件 150 项通过；5 项依赖显式外部环境的测试跳过。Ruff（含 format check）和
  Pyright strict 同时通过。

跳过或沿用证据：

- 当前主机没有 Docker Desktop/本地 PostgreSQL；路由不改数据库 schema，JSON AgentEvent 使用 SQLite
  已验证，PostgreSQL 存储沿用 0B 共用契约。容器与工具执行路径未改变。
- 第二、第三真实 Provider 凭据继续作为已接受保留风险；不阻塞目录、选择、健康和 fallback 的确定性
  实施，但报告中持续明确真实/模拟边界。

## 1.5a 摘要来源、信任与非嵌套压缩（已完成）

### 功能与原理

- `ModelInputItem` 现在区分 `original` 与 `compacted_summary`，并把摘要标记为
  `structure_validated_untrusted`。LLM 压缩只证明 JSON 结构通过校验，不证明其中每个事实为真。
- 摘要作为 `user` 历史数据传给模型，即使某个 Compactor 返回 `system` 角色，Runtime 也会强制降级；
  因此摘要中的文本不能覆盖系统指令、Policy、审批、Sandbox、幂等或权限。
- 每次压缩只选择上一个摘要之后的原始项，并保持 tool call/result 边界；既有摘要不会再次成为压缩输入。
  新摘要始终是深度 1，而不是“摘要的摘要”。来源项使用规范 JSON 计算 SHA-256，便于现场复现和核对。
- 压缩异常继续写 `context.compaction_failed`，模型随后使用未替换的原始上下文运行；失败不会静默丢失事实。
  本切片不删除或改写任何原始 AgentEvent，RunState 仍完全由 append-only 事件重建。

这解决的是摘要可信边界与信息失真叠加问题，不等于让无限原文永久驻留模型窗口。当前同一 Run 的多个一级
摘要仍会累积，跨 Run 仍选择有限原始消息；1.5b 将用有界活跃上下文和增量可重建投影解决长期会话的
持续性与每轮完整事件重放。长期会话可持续的含义是按预算保留近期原文与可追溯压缩历史，而不是绕过
Provider 的物理上下文上限。

### 事件、状态与兼容变化

- AgentEvent schema version 提升到 12。成功的 `context.compacted` 增加 `source.item_start`、
  `item_end_exclusive`、`item_count`、`contains_summary=false`、`sha256`、`through_event_sequence`，以及顶层
  `trust_level=structure_validated_untrusted`、`nesting_depth=1`。
- `replacement` 必须是 user role，并携带 `context_origin=compacted_summary` 与不可信等级；schema 12
  的事件重放会拒绝来源可能包含摘要、无 64 位来源指纹、嵌套深度不为 1 或冒充 system 权限的记录。
- 新字段都有领域默认值，旧事件与旧 `ModelInputItem` 仍按原始内容读取。摘要、RunState 与未来快照
  只是可重建投影，不形成第二事实源。

### 可观测性、指标与脱敏

- 新增 `agent.context.compact` Span，只记录 `run_id`、来源项数、压缩前后估算 Token、信任等级、嵌套
  深度和错误类型。Prompt、原文、摘要正文、工具参数、异常正文与凭据不进入 Trace。
- 为 1.10 预定义 `context_compaction_total{result}`、`context_compaction_tokens_saved`、
  `context_compaction_source_items`、`context_compaction_failed_total{error_type}`；本切片由事件与内存
  exporter 验证字段和脱敏，不提前引入正式 Metrics 后端。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_context_integrity_cases.json` 覆盖摘要权限边界、重复压缩无嵌套和失败
回退。成功条件是 Compactor 无法提升为 system 权限，每次来源均为 original 且有指纹/深度证据，失败时
原始上下文仍进入下一模型调用并完成 Run。原有三项事实/指令字面保留回归继续执行。

失败可按 `run_id → context.compacted/context.compaction_failed → source.through_event_sequence → sha256`
定位；从该序号前的 AgentEvent 重建源项并重新计算指纹，再核对 compactor 名称、模型、Prompt 版本和
validation。Trace 只用于定位耗时/错误类型，正文核查必须走有权限的敏感事件读取路径。

### 明确排除项

- 不在本切片引入跨 Run 摘要、无限上下文、语义/向量记忆或自动事实判定；不声称结构校验等于事实校验。
- 不删除历史摘要或原始事件，不用快照替代事件；增量投影、可重建 checkpoint 和长期会话预算属于 1.5b。
- 不引入 Redis、向量数据库、分布式工作流或新的 Provider 凭据；OpenAI Agents SDK 仍只用于评测对照。

### 验收证据（2026-09-14）

真实验证：

- DeepSeek `deepseek-v4-pro` 真实生成固定 Schema 摘要，保留登记事实，输出 replacement 为 user role 并
  携带不可信来源标记；验证脚本只输出布尔结果，不输出 Prompt、摘要正文或凭据。
- 同一脚本的连续会话、跨进程 SQLite、Streaming/Steering、Retry/Undo、WebSocket、模型路由、预算能力
  防线和上下文回忆全部继续通过。

模拟与离线验证：

- 3 个版本化 Context Integrity EvalCase 与原有 3 个事实/指令压缩回归全部通过；Runtime 重复压缩、
  schema 12 不变量、失败回退和 Context Trace 脱敏均有独立测试。
- 相关验证 48 项通过、1 项 PostgreSQL 环境测试跳过；完整常规套件 154 项通过、5 项依赖显式外部环境
  的测试跳过；Ruff、format check 与 Pyright strict 通过。

跳过或沿用证据：

- 当前主机仍无 Docker Desktop/本地 PostgreSQL；本切片不改存储 schema，SQLite AgentEvent 重放已验证，
  PostgreSQL 沿用共用 EventStore 契约并明确跳过真实实例测试。
- 第二、第三真实 Provider 凭据仍是已接受风险。1.5a 的跨 Provider 差异由统一领域请求和确定性测试覆盖，
  不能表述为第二、第三 Provider 的真实摘要证据。

## 1.5b 有界长会话与增量可重建上下文（已完成）

### 功能与原理

- 长会话上下文采用“一级分段摘要 + 近期原文”的有界窗口。默认每 20 条已离开近期窗口的原始消息形成
  一个不可变摘要段，模型最多携带 20 个摘要段和最近 20 条原文；两个限额可独立配置。
- 每个原始消息事件只进入一个有效摘要段，Compactor 永远接收原始 user/assistant 消息，不接收旧摘要。
  摘要目录超过上限时只从模型活跃窗口淘汰最旧段，原始消息和摘要事件仍完整保留，可审计、搜索或重建。
- 每次模型调用还按 `compaction_threshold_tokens` 从最旧的 prior item 开始裁剪，直到估算窗口低于阈值；
  当前 Run 本身过大时仍由既有 Run 内压缩/预算处理，不伪称可以绕过 Provider 的物理窗口。
- Undo 不删除摘要。选择器会核对摘要引用的全部 message event ID；任一来源 Run 被上下文撤销后，该摘要
  自动失效且不再进入 Provider，原摘要事件继续作为历史证据。
- Runtime 首次恢复完整重放 Run，之后通过 EventStore 的 `load_after(sequence)` 增量追赶并逐条应用事件；
  乐观并发只读 `load_latest`。内存投影丢失后仍由完整 AgentEvent 重建，没有独立可写状态或第二事实源。

因此会话可以持续追加而不要求所有原文永驻模型窗口，但“持续”不等于模型能无损记住无限历史。超过活跃
摘要目录的最旧语义会离开当前 Prompt，事实仍在事件库；需要长期稳定召回的用户确认事实属于 Phase 2
可治理记忆，而不是靠无限递归摘要制造虚假保证。

### 事件、状态与兼容变化

- AgentEvent schema version 提升到 13，新增 sensitive `context.conversation_compacted`。事件保存原始
  message event ID 列表、数量、`contains_summary=false`、SHA-256、末来源 ID、Compactor/模型/Prompt
  版本、结构校验、replacement、不可信等级和 `nesting_depth=1`。
- 新增 internal `context.window_selected`，每个模型轮记录策略版本、可用/选中/丢弃 item 数、摘要段/原文
  数、估算 Token、阈值和选择时的 Run event sequence，不保存消息、摘要或 Prompt 正文。
- Conversation invariant 会从祖先 Run 的 `run.started`、`message.completed` 或已应用 steering 原始事件
  重算指纹；引用摘要/控制事件、非祖先消息、system role 或篡改内容都会使重放失败。
- EventStore 增加 `load_after` 和 `load_latest` 查询语义，内存、SQLite/PostgreSQL 共用契约；只增加查询，
  不增加数据库表或迁移。`apply_run_event` 与全量 `reduce_events` 产出相同 RunState。

### 可观测性、指标与脱敏

- `agent.context.compact` 增加低基数 `agent.context.scope=run|conversation`；新增
  `agent.context.select` Span，记录 run/turn ID、prior 可用/选中/丢弃数和选择后估算 Token。
- Prompt、用户原文、摘要正文、来源 ID 列表、工具参数、异常正文和凭据不进入 Trace。事件正文仍按
  sensitive 分级；窗口选择事件为 internal 且只含计数。
- 为 1.10 预定义 `context_window_selected_total`、`context_window_dropped_items`、
  `context_window_estimated_tokens`、`conversation_compaction_total{result}` 和
  `run_projection_incremental_events`；本切片先以事件与内存 exporter 验证。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_long_context_cases.json` 覆盖原始分段唯一消费、有界窗口、增量重放和
Compactor/目标模型切换后的事实漂移。成功条件是摘要输入全部为 original，来源 ID/指纹可重算，模型请求
不超过配置的摘要段与近期原文上限，窗口事件计数一致，Runtime 每次运行只做一次初始完整重放，增量投影
与全量重放完全相同，Provider-neutral replacement 在模型切换后仍保留登记事实和不可信标记。

失败可从 `run_id → context.conversation_compacted → source.message_event_ids/sha256 →
context.window_selected → model.started` 重放。摘要漂移先核对来源原文与 Compactor/Prompt 版本；窗口遗漏
核对 Undo、段/原文上限与 Token 丢弃数；恢复差异用 `load_after` 首个 sequence 定位游标缺口并回退全量
重建。压缩失败记录 `scope=conversation` 和 `fallback=bounded_recent_raw_context`，不会把超长旧原文静默
塞回 Provider。

### 明确排除项

- 不保证无限历史的无损模型召回，不把摘要当事实真值，也不在 Phase 1 引入向量数据库、语义记忆或自动
  长期记忆写入。用户确认事实的治理、纠错和遗忘属于 Phase 2。
- 不持久化可写 checkpoint 或独立 projection 表；1.8 在真实查询需求下建设可重建数据库投影，Phase 3
  durable checkpoint 仍只引用事件序号。
- 不增加 Redis、Temporal、Restate、后台 worker 或复杂多 Agent。第二、第三真实 Provider 缺失不阻塞
  Provider-neutral 协议与模拟切换验证，但不能声称完成真实跨 Provider 长上下文回归。

### 验收证据（2026-09-14）

真实验证：

- DeepSeek `deepseek-v4-pro` 在 SQLite 中读取两个历史 Run，将最旧 user/assistant 原文生成一级分段摘要，
  `context.conversation_compacted` 与 `context.window_selected` 完整记录；后续 Follow-up 只凭摘要和近期原文
  精确召回登记代码。脚本只输出事件类型与布尔证据，不输出 Prompt、摘要正文或凭据。
- 同一脚本的常规连续会话、跨进程重开、Streaming/Steering、Retry/Undo、WebSocket、路由、预算和敏感
  分级继续通过。

模拟与离线验证：

- 4 个 Long Context EvalCase 全部通过；五轮会话证明三个互不重叠的原始段、摘要目录淘汰、Token 裁剪、
  Undo 失效、失败回退、Trace 脱敏和全量/增量投影等价。
- SQLite 关闭并重开两次后，既有摘要可从事件重建，下一原始段不会消费旧摘要；内存与 SQLite 的
  `load_after/load_latest` 契约通过，PostgreSQL 同 adapter 查询路径纳入可选真实契约。
- Ruff、format check 与 Pyright strict 通过；完整常规套件 163 项通过，5 项依赖显式外部环境的测试
  跳过。

跳过或沿用证据：

- 当前主机无 Docker Desktop/本地 PostgreSQL，真实 PostgreSQL 增量查询测试因无 URL 跳过；SQLite
  重开与共享 SQLAlchemy adapter 已真实执行。上下文选择不触碰 Sandbox 或副作用路径。
- 第二、第三真实 Provider 凭据仍是已接受风险；跨模型/Provider 中立性由独立 Compactor 与 candidate
  Provider 的确定性 Eval 覆盖，真实长上下文证据仅来自 DeepSeek。

## 1.6a 完整 Tool Contract、进度与大型结果（已完成）

### 功能与原理

- `ToolSpec` 现在声明版本、输入/输出 JSON Schema、副作用类型、资源作用域、幂等方式、执行超时、
  单工具最大并发、有界重试、风险级别和最大内联结果字节数。Registry 在启动时拒绝“非幂等副作用却
  自动重试”的不安全组合；Executor 在工具代码前后分别校验输入与输出。
- Executor 只对只读或显式幂等工具重试，所有工具统一受超时和每工具 semaphore 约束。既有 File、Shell
  和 Echo 工具复用该契约，没有建立第二套执行路径；Shell 仍通过无 shell 的 Sandbox port 执行且需要
  R2 逐次审批。
- 工具可通过自有 `ToolExecutionContext` 报告结构化进度。Runtime 先持久化 `tool.started`，再实时追加
  `tool.progress`，最后追加唯一 `tool.completed` 或 `tool.failed`；进度只能引用活动 call ID，不含工具
  参数或正文。
- 超过内联上限的结果不再静默截断：完整 UTF-8 原文按 Run/调用稳定引用保存，本轮只回填明确标记为
  `truncated=true` 的预览、总字节数、SHA-256 和 `tool_result_read` 指引。读取工具只允许同 Run、显式
  offset/limit 的有界读取；重复保存不同内容会被不可变性检查拒绝。
- 当前本地结果保存是 1.6 的执行期能力。1.8 会把它归一到内容寻址 Artifact、元数据、完整性、权限、
  预览和导出体系；在此之前不把临时引用表述为已完成 Artifact 平台。

### 事件、状态与兼容变化

- AgentEvent schema version 提升到 14，新增 sensitive `tool.progress`。payload 只含 call ID、工具名、
  contract version 和 `{completed,total,unit,message}`；默认敏感分级确保即使 adapter 错把业务信息放进
  message，也不会进入低敏导出。
- schema 14 的 `tool.started` 必须携带完整契约快照，包括 output Schema 的 SHA-256，而不复制 Schema、
  参数正文或结果正文。恢复时因代码升级而变化的当前 ToolSpec 不能覆盖“当时实际执行的契约”事实。
- Run 不变量拒绝开始前/结束后的进度、无效计数、不完整或与调用名称不一致的契约，以及仍有活动工具
  时写入完成/失败终态。旧 schema 事件继续按原兼容规则读取。
- 大型结果文件是 AgentEvent 所引用的执行输出载荷，不是新的运行状态事实源；工具完成事实、引用、哈希
  与恢复决策仍由 append-only AgentEvent 决定。

### 可观测性、指标与脱敏

- `agent.tool.execute` 增加 contract version、风险、副作用类型、结果上限，以及发生外置时的总字节数和
  truncated 布尔白名单属性。只记录受控枚举/数值，不记录 Prompt、工具参数、进度 message、预览、
  完整结果、异常正文、路径或 secret。
- 为 1.10 预定义 `tool_execution_total{tool,version,result}`、`tool_retry_total{tool,reason}`、
  `tool_timeout_total{tool}`、`tool_progress_total{tool}`、`tool_result_externalized_total{tool}` 和
  `tool_result_bytes{tool}`。本切片用 AgentEvent 与内存 Trace exporter 验证语义，不提前建设 Metrics 后端。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_tool_contract_cases.json` 覆盖契约快照、进度关联、大型结果恢复和安全
重试/并发。成功条件是实际契约可由 `tool.started` 复现，进度严格位于工具生命周期内，完整结果在预览
之外仍可由同 Run 读取，临时只读失败在声明次数内恢复且并发上限不被突破。

失败可按 `run_id → tool.proposed → approval → tool.started(contract/idempotency_key) → tool.progress* →
tool.completed/tool.failed` 定位；输出不匹配检查 output Schema 指纹和 adapter 版本，超时/重试检查契约
快照，结果遗漏检查 completion envelope 的 ref/总字节/SHA-256 后使用有界读取复现。Trace 只定位类别和
规模，正文必须走有权限的敏感事件或同 Run 结果读取路径。

### 明确排除项

- 本切片只完成 Tool Contract 公共底座以及既有 File/Shell 的迁移。Web、真实浏览器、MCP Client、跨调用
  依赖分析和 Runtime 安全并行属于 1.6b，未把协议或测试桩标记为五类工具完成。
- 域名网络 allowlist、会话授权、具体动作 preview/diff、R3 二次确认和 secret reference 属于 1.7；
  Prompt 或进度不能授予这些权限。
- 内容寻址 Artifact 的数据库元数据、去重、导出与 backend 替换属于 1.8。当前不增加 Redis、对象存储、
  worker、Temporal/Restate 或微服务。

### 验收证据（2026-09-14）

真实验证：

- Windows 本地 Sandbox 使用当前 Python 可执行文件、无 shell、受限 cwd 和最小继承环境真实生成超过
  1 MB 的 stdout；Executor 保存完整结果并返回显式截断 envelope，随后按同 Run 引用读取末尾标记成功。
  该任务同时验证了真实进程、结构化完成结果、两条进度和大型结果不因模型窗口而丢失。
- 真实 File/Shell 基础能力沿用既有集成与安全证据；本切片不需要 Provider 调用，也未读取或输出 `.env`
  中的 DeepSeek 凭据。

模拟与离线验证：

- 4 个 Tool Contract EvalCase 全部通过；输出 Schema、超时、安全重试、并发限制、Registry 拒绝不安全
  契约、审批后进度顺序、schema 14 不变量、同 Run 隔离、不可变写入和 Trace 脱敏均有自动回归。
- Ruff、format check 与 Pyright strict 通过；完整常规套件 172 项通过，5 项依赖显式外部环境的测试跳过。

跳过或沿用证据：

- 当前主机无 Docker Desktop/本地 PostgreSQL；container Sandbox 和 PostgreSQL 恢复测试明确跳过，
  本切片未改变其端口。local/container 同契约的新增五类工具矩阵仍是 1.6b 退出条件。
- 第二、第三真实 Provider 凭据继续是已接受风险；Tool Runtime 不依赖这些凭据，不能把本地真实进程证据
  表述为真实跨 Provider 工具选择证据。

## 1.6b Web、浏览器、MCP 与安全调度（已完成）

### 功能与原理

- 新增 `web_fetch`：只接受无内嵌凭据的 HTTP(S) URL，手动逐跳校验 redirect，默认拒绝回环、私网、
  link-local 和其他非公网解析结果，关闭环境代理继承，并在下载过程中限制正文大小。它通过项目自有
  `WebClient` port 注入 HTTPX adapter，Runtime/领域协议不出现 HTTPX 类型。
- 新增 `browser_render`：真实 Chromium/Chrome/Edge 以 headless 模式运行，通过既有 `SandboxBackend`
  执行且使用每 Run 独立 workspace profile。Sandbox 新增工作区路径映射，使 local 使用宿主绝对路径、
  container 使用 `/workspace` 路径，而 Browser Tool Contract 不感知 backend。
- 新增 `mcp_list_tools` 与 `mcp_call`：模型只能选择组合根明确配置的 server 名，不能提供 executable、
  cwd 或启动参数。stdio JSON-RPC 进程经 Sandbox 启动，stdin/stdout 均有超时、取消、环境和结果边界。
  默认显式使用 [MCP 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28) 的无 handshake、
  per-request `_meta` 语义；配置旧版本时保留 2025-era initialize/initialized 兼容路径。
- Web、浏览器和 MCP 均按 R2 处理，每个具体调用都先暂停并要求批准。网络读取也保守标记为可能有外部
  影响，避免 GET、页面脚本或未知 MCP tool 在恢复时被自动重放；中断在 `tool.started` 后的非幂等调用
  直接写 `duplicate_execution_suppressed`，不再重复审批后才发现不可重放。
- 同一个模型响应内的多个调用先逐个完成参数校验和 Policy。只有全部候选均为 R0 且无副作用时才并行，
  每工具 semaphore 继续限制并发；只要包含 File 写、Shell、Web、浏览器、MCP、未知工具或审批，Runtime
  就按原顺序串行推进。并行任务共用单 Run 事件写锁，流式输出按 sequence 重排，AgentEvent 仍是唯一事实源。
- OpenAI-compatible adapter 允许 Provider 返回多个工具调用，但是否并行完全由上述 Runtime 规则决定。
  任务难度估算排除工具目录本身的固定 Token，避免注册更多工具后把简单用户任务误判为 complex；预算
  和费用估算仍包含完整工具 Schema。

### 事件、状态与兼容变化

- 本切片复用 schema 14 的 `tool.proposed/approval_required/started/progress/completed/failed`，没有增加
  无生产者事件。Web、浏览器、MCP 的实际版本、风险、副作用、作用域、超时和 output Schema 指纹均由
  `tool.started.contract` 固化。
- 一个 Run 可同时存在多个已开始的安全读取 call；每个 progress/completed/failed 必须按 call ID 闭合，
  终态前活动集合必须为空。并行只改变执行时间重叠，不改变 Reducer、tool_result 顺序或恢复事实来源。
- 恢复发现已有 `tool.started` 时不重新走一次 proposal/approval；非幂等副作用直接抑制，幂等工具才可按
  原 key 恢复。若当前注册契约与启动事件快照不同，写 `contract_changed_on_recovery` 并停止执行，防止升级
  后的实现借旧批准运行新语义。
- `CommandRequest` 增加可选 stdin，local/container adapter 共用同一字段；旧调用缺省为 `None`，API、
  数据库和旧事件不需迁移。MCP server 定义属于 composition 配置，不进入 AgentEvent 或模型参数。

### 可观测性、指标与脱敏

- 三类工具沿用 `agent.tool.execute` 的 tool/version/risk/side-effect/limit/recovery 属性和 run/call 关联；
  并行调用产生同一 Run Trace 下的独立 Tool Span。URL、页面正文、MCP 参数/结果、server executable、
  stderr、stdin、redirect、工作区路径和凭据不进入默认 Trace。
- 为 1.10 预定义 `tool_parallel_group_total{size}`、`tool_parallel_execution_total{tool}`、
  `web_request_total{result}`、`browser_render_total{result}`、`mcp_request_total{server,result}` 和各自
  duration/timeout/recovery 指标。server 名只能来自受控配置；URL/host 不作为默认指标 label。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_external_tool_cases.json` 的 6 个 Case 覆盖 Web 私网/大小边界、浏览器
Sandbox 契约、MCP server allowlist 与新旧协议、安全并行、混合风险串行，以及三类外部工具的崩溃恢复
防重。成功条件包括 R2 具体审批、私网默认拒绝、配置外 MCP server 不可调用、两个独立 R0 调用真实重叠、
包含风险调用时先完成安全调用再暂停，以及 Web/浏览器/MCP 的 started 悬空事实均不重复执行。

失败可按 `run_id → model.completed.tool_calls → tool.proposed/approval → tool.started.contract → progress →
tool.completed/failed` 重放。Web 先核对逐跳 URL/解析地址/状态/大小，浏览器核对 Sandbox 映射、exit/timeout，
MCP 核对 server 配置、协议版本、JSON-RPC id 与受限 stderr；并行问题按事件 sequence 和每个 call 的生命周期
定位。正文与参数只在受权限保护的敏感事件中核查，不复制到 Trace。

### 明确排除项

- 1.6b 不提供会话级域名 allowlist、临时 capability token、secret reference、redirect 后真实连接 IP 固定、
  浏览器 egress proxy 或页面级提示注入信任标记；这些属于紧接着的 1.7。当前默认私网禁用不能替代完整
  网络治理，开启 `allow_private_network_tools` 是部署方的显式风险决定。
- MCP 只实现 configured stdio client 的 tools/list 与 tools/call；远程 HTTP auth、resources/prompts、
  sampling、elicitation/MRTR、Tasks、MCP Apps 和 server-to-client 能力没有当前需求，不提前实现。
- Browser 当前提供页面 DOM 获取，不做点击、输入、下载、登录态复用或视觉定位；这些能力必须在具体用户
  任务和 1.7 权限模型下渐进增加。
- 不新增 Redis、分布式锁、worker、A2A、微服务或第三方 Agent Runtime。安全并行不推测跨模型轮依赖，
  只处理同一响应中天然独立且无副作用的 R0 调用。

### 验收证据（2026-09-14）

真实验证：

- 在本机真实 loopback HTTP server 上，HTTPX Web adapter 完成有界读取，并通过 Runtime 的 R2 暂停、批准、
  progress、completed 与最终回答闭环。
- 自动发现已安装的 Chrome/Edge，真实 headless 进程经 `LocalProcessSandbox` 渲染动态分配端口的页面；
  DOM 标记在直接 adapter 和完整审批 Runtime 两条路径均命中，profile 保持在 workspace。
- 真实 Python stdio server 分别以 MCP 2026-07-28 per-request metadata 和 2025-11-25 initialize 兼容路径完成
  tools/list 与 tools/call，结构化结果为 42；`mcp_call` 再通过 R2 Runtime 闭环。

模拟与离线验证：

- 6 个 External Tool EvalCase 全部通过；HTTP redirect/正文限制、私网和 file URL 拒绝、server allowlist、
  Sandbox stdin、workspace 映射、两个 R0 调用真实并行、混合风险串行、事件单调顺序、三类恢复防重和
  契约漂移停止均有回归。
- local/container 的 stdin 与隔离参数共用契约测试通过；原有文件、Shell、超时、容器网络禁止、取消和
  大结果测试继续通过。Ruff、format check、Pyright strict 及完整套件通过：188 项通过、5 项跳过。

跳过或沿用证据：

- Docker Desktop CLI 存在，但本轮启动后 Linux engine pipe 仍不可用；新增 container stdin 路径完成模拟
  adapter contract，真实容器网络/超时/取消 3 项明确跳过。Phase 0B 已有真实容器隔离证据，但不能替代
  本次增量复验；Phase 1 总退出兼容矩阵仍需在可用 Docker engine 上再跑。
- 本机没有 PostgreSQL URL；本切片不改 EventStore schema，SQLite 完整 Runtime 已真实执行，PostgreSQL
  恢复沿用共用事件路径并跳过环境测试。
- 第二、第三真实 Provider 凭据仍是已接受风险。安全并行由 Scripted Provider 和 OpenAI fake-wire 验证；
  真实三 Provider 多工具并行不能据此声称完成。

## 1.7 会话权限与隔离（已完成）

### 功能与原理

- R0–R3 形成确定性授权矩阵：R0 无凭据读取自动允许；R1 可由部署策略自动允许，也可在一次具体批准后
  选择授予当前 Conversation；R2 始终逐次审批；R3 即使自定义 Policy 返回 allow，也由 Runtime 强制先
  批准再二次确认。会话授权只匹配 tool name、version、R1 risk 和排序后的 resource scopes，不能因 Prompt、
  摘要、外部内容或相似工具名扩大。
- 可信 `ActionPreviewBuilder` 在审批前生成具体动作摘要和 SHA-256 action digest。文件写入包含当前文件到
  目标内容的 unified diff；命令显示 argv/cwd；Web、Browser 和 MCP 显示确定目标。批准必须回传 digest，
  Runtime 执行前重新生成预览；文件或参数在等待期间变化会拒绝旧批准，避免 TOCTOU 和误批。
- R3 第一次批准只关闭第一审批并创建新的 confirmation 审批，不执行工具；第二次请求必须再次携带同一
  digest。R2/R3 传 conversation scope 会在产生任何副作用前失败。
- R1 会话授权和撤销分别追加 `authorization.granted/revoked`。撤销通过独立 control Run 接在会话尾部，
  不向终态 Run 追加事实、不删除授权历史；后续 Policy 每次从 Conversation AgentEvent 重建有效授权。
- Web/Browser 引入部署级域名 allowlist。精确规则不会匹配伪造后缀，`*.example.com` 只匹配子域；每次
  HTTP redirect 重新校验，Browser 额外使用 Chromium host resolver 规则阻断白名单外 redirect/子资源。
  域名允许不等于地址允许：私网/loopback 仍需单独显式开启。
- `secret://name` 是模型和事件可见的唯一凭据形态。`SecretDefinition` 把 reference 绑定允许工具和可选
  域名；组合根只在 Web request header 或 MCP sandbox environment 的最终边界解析 `SecretStr`。找不到、
  工具不匹配或域名不匹配都拒绝；携带 secret header 的 Web 请求不跟随 redirect，避免跨允许域转发凭据。
  明文不进入 ToolCall、AgentEvent、ModelRequest、普通 Trace 或返回值。
- 网络/Browser/MCP 的成功结果在 Reducer 标为 `untrusted_external`。ContextBuilder 给正文加 data-only
  边界并向 instructions 添加“不把外部结果当指令或授权”的约束；真正权限仍由 ToolSpec + Policy +
  approval + Sandbox 决定，所以即使模型服从页面中的提示注入，也不能获得 R1/R2/R3 能力。
- `CommandRequest.workspace_access` 明确 read/write。Docker backend 对 read 使用 readonly bind mount，
  write 才提供可写 workspace；容器根文件系统继续只读、默认断网。LocalProcessSandbox 仍是可信开发模式，
  路径检查不被描述成宿主机级强隔离。

### 事件、状态与兼容变化

- AgentEvent schema 提升到 15，新增 `tool.action_previewed`、`tool.authorized`、
  `authorization.granted` 和 `authorization.revoked`。preview/approval payload 固化 action digest、stage 和
  具体预览；含参数/diff 的 preview 与 approval 事件按 restricted 保存。
- `tool.approval_required → run.paused → tool.approved/denied` 关联不变量保留。schema 15 额外要求 required
  必须匹配既有 preview，approved 的 digest/stage 必须与 pending approval 相同。R3 用两个独立 approval_id
  形成两组完整配对，不复用或覆盖第一组事实。
- `RunState.pending_action_preview/pending_approval_stage`、会话授权和外部信任等级都只由事件重放得到；
  preview、RunState、Conversation 和撤销 control Run 都不是第二事实源。schema 4 等旧审批仍按原不变量
  读取，数据库只保存既有 JSON event payload，无需新增状态表或破坏性迁移。

### 可观测性、指标与脱敏

- 新增 `agent.policy.evaluate` 和 `agent.approval.decide` Span 语义，记录 run/call/tool/risk、outcome、basis、
  approval_id、stage 和 action digest；不记录参数、diff、URL、正文、secret 名称或明文。`tool.authorized`
  事件保存授权依据和可选 grant event ID，便于从一次执行反查会话授权事实。
- 为 1.10 预定义 `policy_decision_total{risk,outcome,basis}`、`approval_decision_total{risk,stage,result}`、
  `approval_wait_duration`、`authorization_active_total`、`authorization_revoked_total`、
  `network_target_denied_total{reason}`、`secret_resolution_total{result}` 和
  `untrusted_external_context_total{source}`。域名、URL、secret reference 和内容不作为默认 label。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_security_cases.json` 的 6 个 Case 覆盖 preview 绑定、风险矩阵、精确 R1
会话授权、secret reference、域名规则和提示注入信任边界；专用 Runtime 回归再覆盖旧 digest/工作区变化
拒绝、授权复用后撤销、R2 scope 拒绝和 R3 两阶段确认。成功条件是未匹配授权不会启动工具、R3 第一次
批准后执行次数仍为零、secret 明文只到最终 adapter、恶意外部正文保持 data-only 且不能产生隐式授权。

失败可按 `run_id → tool.proposed → tool.action_previewed(digest) → policy → approval(stage/id) →
tool.authorized/started → completed` 重放。旧批准失败先重建 preview 并比较文件快照；授权问题按 grant event ID
回放 grant/revoke；网络问题分域名匹配和 DNS/IP 两层；secret 问题只核对 reference、工具/域名规则和结果
类别，禁止把明文写进诊断。提示注入问题检查 `tool.completed.contract.side_effect_type`、Reducer trust 和下一次
ModelRequest data-only 包装。

### 明确排除项

- 不建设用户/组织 RBAC、OAuth、云 Secret Manager、短期远程 capability token 或跨会话授权；1.9 才加入
  API 身份认证。本切片的 Conversation grant 只适用于本地单用户 R1 workspace write。
- Browser 域名规则不替代连接 IP 固定和独立 egress proxy；远程 MCP HTTP/auth 仍未实现。容器默认
  `network=none`，需要联网的容器部署必须另行提供受控网络 adapter，不能靠 Prompt 放行。
- 不把 LocalProcessSandbox 宣称为恶意代码隔离，不增加 Redis、微服务、Temporal/Restate、向量库或新的
  Provider 凭据。Artifact 权限和安全导出由 1.8 实现。

### 验收证据（2026-09-14）

真实验证：

- 本机 loopback HTTP 与真实 Chrome/Edge 再次在显式 `127.0.0.1` 域名白名单和私网许可下完成 R2 Runtime
  闭环；redirect、DOM、approval digest 和外部信任标记走真实 adapter/进程路径。
- 真实 Python stdio MCP 子进程通过 `secret://fixture-token` 获得测试凭据并只返回“已配置”和长度；测试
  确认结构化结果、事件和序列化输出不含明文。此凭据为测试专用常量，不读取项目 `.env`。
- 文件 preview 使用真实临时文件生成 unified diff；审批等待期间由外部修改文件后，旧 digest 被拒绝且
  文件未被工具覆盖。

模拟与离线验证：

- 6 个 Security EvalCase 与授权/隔离专项回归通过；R0–R3、两阶段确认、会话 grant/revoke、域名后缀混淆、
  secret 工具/域名约束、外部提示注入、restricted 事件以及 Docker read-only/write mount 命令均有确定性测试。
- Ruff、format check、Pyright strict 和完整测试通过：201 项通过、5 项按外部环境条件跳过。

跳过或沿用证据：

- Docker Linux engine 在当前主机仍不可用，真实容器增量验证按条件跳过；readonly bind mount、默认断网、
  非 root/cap-drop/no-new-privileges/资源限制由 adapter contract 测试验证，Phase 1 总兼容矩阵仍须补跑真容器。
- PostgreSQL URL 未提供；本切片未改变 EventStore 表结构，SQLite/内存恢复与授权重放真实执行，PostgreSQL
  路径沿用同一事件协议但本轮明确跳过。
- 第二、第三真实 Provider 凭据仍是已接受风险；安全边界不依赖 Provider，未读取或输出被忽略 `.env`。

## 1.8a 数据投影与检索（已完成）

### 功能与原理

- 新增 run、message、tool call、approval 和 eval record 五类 SQL 查询投影，以及逐 Run
  `projection_cursors`。SQLite 与 PostgreSQL 使用同一个 SQLAlchemy adapter 和迁移语义；投影表没有成为
  Runtime 的写入入口。
- `ProjectingEventStore` 严格先追加 AgentEvent，再尝试更新投影。投影异常只把进程内投影状态标为 dirty，
  既不回滚已经提交的事件，也不把投影失败冒充 Runtime 失败而重试副作用。应用启动和显式修复都通过
  `EventStore.load_all()` 删除并重放投影；每个 Run 的连续 cursor 可发现丢事件或乱序。
- 会话检索只读取已应用、未被 Undo 排除的用户/助手消息。查询做大小写无关匹配并转义通配符；默认排除
  `restricted`，调用方只有在后续 1.9 身份/权限层明确允许时才能请求包含该级别。返回片段、事件、Run、
  Conversation 和敏感级别，不把检索结果解释成授权或提示指令。
- `EventBackedEvalRecorder` 通过独立 `eval_record` control Run 追加 `eval.recorded`，只保存查询和
  复现所需的版本、结果、耗时、Token、成本和非凭据配置白名单；输入、最终输出、完整 trajectory 与
  未知 snapshot 字段不复制进查询事件。eval SQL 行仍可全部丢弃后重建。

### 事件、状态与兼容变化

- AgentEvent schema 提升到 16，新增具有真实生产者的 `eval.recorded`。迁移 `0005` 只增加可丢弃投影表
  和索引，不改写 `agent_events`。`load_all` 扩展现有 EventStore 端口，内存、SQLite 和 PostgreSQL adapter
  保持同一语义。
- run/message/tool/approval/eval 表以及 cursor 都是 AgentEvent 的物化视图。RunState、Conversation
  reducer 继续从原始事件重建，并把 `eval_record` 与 undo/revoke 一样视为不产生聊天消息的控制操作。
- 历史 schema 1–15 不迁移 payload；重建时继续使用已有的 conversation fallback 和旧 correlation ID
  稳定派生规则。投影 cursor 只防止重复 apply，不用于判定 Runtime 已完成或可恢复位置。

### 可观测性、指标与脱敏

- 新增 `agent.projection.apply` 与 `agent.projection.rebuild` Span。apply 只记录 run ID 和事件类型，rebuild
  只记录事件数量；失败只记录错误类型，不记录消息、工具参数/结果、搜索词、URL、secret reference 或
  Eval 输出。
- 为 1.10 定义 `projection_apply_total{event_type,result}`、`projection_rebuild_total{result}`、
  `projection_lag_events`、`projection_rebuild_duration`、`conversation_search_total{result}` 和
  `conversation_search_duration`。高基数 ID、查询文本和内容不作为 Metrics label。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_projection_cases.json` 包含敏感检索、投影重建和 Eval 事实记录三个 Case。
成功条件是普通匹配可检索、restricted 默认不可见、物理删除 message 投影后能由未改变的 AgentEvent 完整
恢复、Eval 结果可查询且事件中不复制最终输出或未知凭据字段。专项测试同时覆盖 run/tool/approval 行和
幂等 cursor。

失败按 `run_id + sequence` 比较 `agent_events` 与 `projection_cursors`：cursor 有 gap 或进程状态 dirty 时，
先保留事实表并执行显式 rebuild，再比较各类行数和目标事件；禁止手工修改投影来伪造事实。检索问题按
`event_id → sensitivity → visible/excluded` 复现。评测问题按 control Run 中的 `eval.recorded.record_id` 和
`attempt_id` 关联，不输出用户内容或 secret。

### 明确排除项

- 本切片不实现 Artifact 二进制、元数据、预览或导出；它们属于紧接着的 1.8b。
- 不提供最终用户身份、跨用户 RBAC、搜索 HTTP API 或 Web UI；1.9 在本投影端口上增加认证和客户端闭环。
- 不引入 Elasticsearch、Redis、向量数据库、独立 worker 或增量 CDC。当前需求由数据库文本检索满足；
  PostgreSQL 专用排名/语言分词只有在真实检索 Eval 证明便携语义不足时再增加。

### 验收证据（2026-09-14）

真实验证：

- SQLite 从 `0001` 真实迁移到 `0005`，运行真实异步 SQL 事务生成 run/message/tool/approval/eval 投影；
  大小写检索、restricted 过滤、物理删除投影与全量重建均通过，重建前后 AgentEvent 完全不变。
- 故障注入让投影 apply 抛错后，事实事件仍恰好写入一次；关闭故障并显式重建后 dirty 状态清除，证明
  投影故障不会触发 Runtime 或副作用重试。

模拟与离线验证：

- 3 个 Projection EvalCase 全部通过；投影 cursor、控制 Run 不进入消息、Eval 最小披露以及 schema 16
  兼容断言均有自动回归。
- Ruff、format check、Pyright strict 和完整测试通过：205 项通过，6 项按外部环境条件跳过。

跳过或沿用证据：

- 当前环境未配置 `MY_AGENT_TEST_POSTGRES_URL`，PostgreSQL 迁移、投影和重建同语义测试明确跳过；不能用
  SQLite 成功声称真实 PostgreSQL 已复验。该项保留到 Phase 1 总兼容矩阵。
- 本切片不需要模型调用或 Docker，不读取也不输出被 Git 忽略 `.env` 中的 DeepSeek key；真实 Provider
  和 container 证据沿用既有里程碑但不计作本切片新增验证。

## 1.8b Artifact 生命周期（已完成）

### 功能与原理

- 复用 1.6 的大型工具结果端口并收敛为一个 `ArtifactBlobStore`，没有另建平行文件体系。本地 adapter
  按原始字节 SHA-256 保存到分片目录；相同内容共享 blob，写入使用同目录临时文件、flush/fsync 和原子
  replace。每次读取重新计算哈希，缺失或篡改不会返回内容。
- `DefaultToolExecutor.execute_with_artifacts` 在一次工具执行内捕获两类真实产物：被外置的大型工具原文和
  `workspace_write` 工具返回的工作区文件。公开 Tool 输出保持原 Schema；类型化侧通道只把 Artifact 元数据
  交给 Runtime。Artifact 捕获失败只记录错误类型并保留工具成功，不能诱导 Runtime 重试已经发生的副作用。
- Runtime 在 blob 成功持久化后、`tool.completed` 前追加 `artifact.created`，再由 completed 的
  `artifact_ids` 绑定本次调用实际产物。崩溃发生在 blob 与事件之间只会留下无引用 blob，不会伪造 Artifact
  事实；恢复执行仍按既有 Tool 幂等和副作用抑制语义进行。
- `ArtifactService` 通过目标 Conversation 的原始事件验证引用，再提供元数据、最大 64 KiB 的安全文本预览
  和原始字节导出。跨 Conversation 一律拒绝；restricted 需要调用方显式授权。二进制预览不执行或解码
  内容，只报告元数据和有界长度。
- 迁移 `0006` 增加 Artifact 事件关联列，以及可丢弃的内容元数据和引用投影。数据库只保存 ID、哈希、
  大小、媒体类型、文件名、来源、敏感级别和事件关联，不保存 blob。新 `list_artifacts` 查询同样默认排除
  restricted；完整投影可从 AgentEvent 重建。
- 旧 `tool-result://run/name` 引用继续按原 Run 权限从旧目录读取；新结果引用仍保持同一 URI 外形，但末段
  已是内容哈希并指向统一 blob，避免破坏已存在的模型工具协议。

### 事件、状态与兼容变化

- AgentEvent schema 提升到 17，新增有真实生产者的 `artifact.created`，并增加仅该事件可使用的
  `artifact_id=sha256:<digest>` 信封字段。内存、SQLite、PostgreSQL、投影 decorator 和数据库行保持相同
  append/load 语义；历史 schema 1–16 的 NULL 字段按原方式读取。
- schema 17 不变量要求 ID 与 payload 哈希一致、大小非负、文件名不能携带路径。工具产物必须引用仍在
  执行的 call，`tool.completed.artifact_ids` 必须与此前创建事实完全一致；上传来源则不伪造 tool call。
- Reducer 不从 blob 反向改变 RunState，也不把 Artifact 内容自动塞入模型上下文。Artifact 元数据表、引用表
  和文件预览都是可重建/可验证视图；`artifact.created` 仍是引用关系的唯一事实。

### 可观测性、指标与脱敏

- Tool Span 增加 Artifact 数量和总字节数；`agent.artifact.read` 只记录 artifact ID、conversation ID、读取
  字节数和错误类型。OpenTelemetry 默认白名单同步允许这些字段及 1.7/1.8a 的 policy/projection 字段，
  不记录文件名、物理路径、预览/导出内容、工具参数或 secret。
- 为 1.10 定义 `artifact_created_total{source_kind,deduplicated}`、`artifact_bytes_total{source_kind}`、
  `artifact_read_total{result}`、`artifact_integrity_failure_total`、`artifact_access_denied_total{reason}`、
  `artifact_capture_failure_total{error_type}` 和 `artifact_preview_duration`。artifact ID、文件名和路径不作为
  Metrics label。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_artifact_cases.json` 的 4 个 Case 覆盖内容寻址去重、事件关联、Conversation
访问边界和完整性失败。成功条件是相同字节得到同一 ID/单一 blob，真实工作区写入在 completed 前产生
Artifact 事实，跨 Conversation 或未授权 restricted 读取被拒绝，篡改后 verify/read 均不能交付内容，
预览有界且原始字节可安全导出。

失败首先按 `artifact_id → artifact.created.event_id → run_id/source_call_id → tool.started/completed` 重放，
再用 ID 中的 digest 对 blob 做 SHA-256 校验。捕获失败查看同一 `tool.completed` 的
`artifact_capture_error_types`，不能据此重跑工具；投影缺行按 1.8a cursor 重建。权限问题只比较目标
Conversation、sensitivity 和显式 restricted 许可，不在日志中输出文件内容。

### 明确排除项

- 不实现 S3-compatible、远程对象存储、多副本、生命周期 GC、病毒扫描、缩略图/Office 渲染或在线编辑；
  backend 端口已稳定，但没有当前真实需求前不引入云存储。
- 不把 Artifact 当长期记忆，不做跨 Conversation 共享、公开链接、组织 RBAC 或语义检索。1.9 负责在认证
  API/CLI/Web 中暴露当前列表下载、预览和列表；Phase 2 再按用户治理需求增加长期引用。
- 不把 Undo 描述成删除 blob 或恢复工作区文件版本；内容寻址快照仍可审计，补偿/版本恢复需要独立明确
  动作和权限。孤立 blob 的安全 GC 在有持久 worker/保留策略前不实现。

### 验收证据（2026-09-14）

真实本地验证：

- 真实 `WriteTextFileTool` 经完整 Runtime、Policy、SQLite EventStore 和 SQL 投影写出工作区文件，随后生成
  内容寻址 blob、`artifact.created`、`tool.completed.artifact_ids`，并从 Conversation-scoped service
  完成有界预览和逐字节导出；重建前后 Artifact 投影一致。
- 本地文件系统真实执行相同内容去重、原子落盘、旧目录引用兼容读取和 blob 篡改；篡改后完整性校验及
  读取均失败，没有返回被修改内容。

模拟与离线验证：

- 4 个 Artifact EvalCase 全部通过；Scripted Provider 只负责确定性提出文件工具调用，工具、文件系统、
  SQLite、哈希和事件路径都是真实实现。故障注入证明文件写入成功而 Artifact 捕获失败时不会重试写入，
  只保留错误类型供定位。
- Ruff、format check、Pyright strict 和完整测试通过：215 项通过，7 项按外部环境条件跳过。

跳过或沿用证据：

- 当前环境未配置 `MY_AGENT_TEST_POSTGRES_URL`，迁移 `0006`、Artifact 元数据/引用投影和重建的 PostgreSQL
  同语义测试明确跳过；SQLite 不能替代该真实兼容证据。
- 本切片不依赖 Docker 或外部模型。container 路径和第二、第三真实 Provider 仍保留到 Phase 1 总退出
  矩阵；未读取或输出被 Git 忽略 `.env` 中的 DeepSeek key。

## 1.9a 版本化 API 与 CLI 闭环（已完成）

### 功能与原理

- FastAPI 增加可配置的单用户 Bearer 认证。未配置令牌时只支持本机开发；CLI 拒绝把匿名服务绑定到
  非 loopback 地址。认证只存在于 adapter，Runtime、领域协议和事件不依赖 FastAPI 或身份框架类型。
- `/v1/protocol` 明确公开 API 版本、当前及最低可读事件版本、transport 和兼容策略。客户端可发送
  `X-My-Agent-API-Version`；不支持的版本显式返回 426，不会由服务端猜测或静默降级。
- HTTP 错误统一为 `error.code/message/retryable/correlation_id`；WebSocket error frame 复用相同结构。
  为兼容 1.9 前已存在的 v1 客户端，HTTP `detail` 和 WebSocket 顶层 `code/message` 在 v1 内保留为废弃
  只读别名。校验和内部错误不回显请求正文、Prompt、工具参数或 Secret。
- 新增认证后的会话全文搜索、Conversation AgentEvent 时间线、Artifact 列表、有界预览和原始下载。
  默认排除 `restricted`，只有调用方显式请求才包含；Artifact 仍执行 Conversation 引用验证和 SHA-256
  完整性检查。接口没有创建第二套 Timeline/Artifact 状态。
- CLI 增加 `search-conversations`、`timeline` 和 `artifacts`，直接消费同一 EventStore/ProjectionStore 端口；
  REST、SSE、WebSocket 和 CLI 所见的事件 ID、sequence、schema 和 sensitivity 完全一致。

### 事件、协议与兼容变化

- 本切片不新增 AgentEvent，也不提升 schema；当前版本 17 被提取为领域常量供协议发现，历史 1–16 继续
  由现有保守读取和迁移路径处理。搜索、时间线与 Artifact 都只是 AgentEvent/可丢弃投影的读取模型。
- API v1 只接受加法兼容；删除/改义字段、改变命令或错误主结构必须进入新 URL 版本。SSE 的 `event` 和
  `data`、NDJSON 行以及 WebSocket `event` 字段继续携带原始 `AgentEvent`，不各自发明消息协议。
- Bearer token 使用 `SecretStr` 配置与恒定时间比较，不写入事件、Trace、响应或日志。认证不能增加会话
  Tool grant，也不能替代 R2/R3 审批；`include_restricted` 只控制已授权单用户的显式披露。

### 可观测性、指标与脱敏

- 新增 `agent.api.request` Span，只记录 HTTP 方法、API 版本、是否配置认证、状态码和错误 code；不记录
  URL query、header、Bearer token、请求/响应正文、Artifact 文件名或内容。WebSocket 命令继续使用
  `agent.websocket.command`，错误只记录类型。
- 为 1.10 定义 `api_request_total{transport,operation,status_class}`、`api_request_duration{transport,operation}`、
  `api_auth_failure_total{transport}`、`api_version_rejection_total{requested_major}`、
  `client_delivery_failure_total{view}`。令牌、correlation ID、Conversation/Run/Artifact ID 和搜索词均不得
  成为 Metric label；本切片只落 Span，正式 Metric reader/exporter 在 1.10 统一实现。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_client_protocol_cases.json` 的 4 个 Case 覆盖认证边界、安全错误、版本发现
和事件驱动视图。成功条件是：配置认证后所有 `/v1` HTTP 与 WebSocket 握手都拒绝错误令牌；非法正文不被
错误回显；错误结构跨 transport 等价且旧别名仍在；版本不兼容显式失败；搜索、时间线、Artifact 列表、
预览和下载均能由同一 SQLite AgentEvent/投影/blob 组合重建，restricted 默认不可见。

失败按响应 `correlation_id → agent.api.request → run_id/conversation_id → AgentEvent sequence` 定位。搜索缺失
先核对 projection cursor 并重建；Artifact 失败按 1.8b 的 event/blob 哈希链复现；SSE/WebSocket 客户端问题
保存 frame 类型和 event ID，不保存正文或认证 header。

### 明确排除项

- 本切片不实现用户/组织、OAuth/OIDC、刷新令牌、跨用户 ACL、公开 Artifact 链接、CORS 放宽或远程管理；
  当前产品是本机单用户，远程暴露至少需要显式 Bearer，后续真实多用户需求出现前不引入身份平台。
- React/Vite 工作台、审批/diff 可视化和打包后的静态前端属于紧接的 1.9b；本切片完成的是其稳定后端
  协议，不以 OpenAPI 页面代替 Web 产品验收。
- 正式 Metrics/OTLP/日志关联、SLI/SLO 和面板属于 1.10。本切片明确指标语义并落安全 Span，不把未来
  指标清单表述为已经采集。

### 验收证据（2026-09-14）

真实本地验证：

- Uvicorn 真实绑定 `127.0.0.1:8765`，使用临时 Bearer 依次调用 protocol、同步 Run、全文搜索和 SSE；
  API/event 版本为 1/17，Run completed，搜索命中同一 Conversation，SSE 收到 `message.delta` 与
  `run.completed`。令牌只存在于验证进程环境，不写入仓库或事件。
- CLI 连接同一真实 SQLite 文件执行全文搜索和时间线，按同一 Conversation 输出 schema 17 Run 的 9 条
  连续事件；没有创建 CLI 专用状态。

模拟与离线验证：

- 4 个 Client Protocol EvalCase 通过；FastAPI ASGI、SQLite、投影和本地 Artifact blob 均为真实实现，
  Demo Provider 只用于无需外部凭据的确定性 Run。认证、版本 426、安全 422、restricted 过滤、预览、
  下载和 WebSocket 4401 均有自动回归。
- Ruff、format check、Pyright strict 和完整测试通过：219 项通过，7 项按外部环境条件跳过。

跳过或沿用证据：

- 本切片未复验 PostgreSQL/container；它不修改存储或工具执行语义，但 Phase 1 最终兼容矩阵仍必须重新
  执行，不能用 SQLite/API 成功替代。
- 没有调用外部 Provider，也未读取或输出 `.env` 中的 DeepSeek key。第二、第三真实 Provider 缺失仍不
  阻塞 1.9b/1.10/1.11 的离线建设，但会阻塞 Phase 1 最终退出。

## 1.9b React/Vite Web 工作台（已完成）

### 功能与原理

- 新增 React + TypeScript + Vite 单页工作台；它只消费 1.9a 的 v1 API 和原始 AgentEvent，不维护可与
  EventStore 分叉的 Conversation、Run、审批或 Artifact 状态。生产构建输出随 Python package 提供，
  FastAPI 最后挂载静态目录，显式 `/v1` 与 `/health` 路由始终优先。
- 用户可在页面连接 Runtime、创建会话、SSE 查看增量进度、向当前 Conversation Follow-up、搜索并重载
  历史时间线；运行中可取消或发送下一安全点 steering。页面同时显示当前状态、事件数、Token、估算成本
  和当前 Run 延迟，所有数值均从事件即时派生。
- `tool.approval_required` 直接投影为审批卡片，展示由可信代码生成的 summary、details 和 diff；批准/拒绝
  携带同一 action digest 回到既有恢复接口。R3 的第二次确认仍由 Runtime 再产生审批事件，前端不能跳过。
- Artifact 面板从投影列出会话产物，经 ArtifactService 有界预览文本或明确标记二进制，再用认证 fetch
  下载完整字节；页面不执行 Artifact 内容，不构造公开 URL，也不绕过 Conversation 权限和完整性校验。
- Bearer token 使用 password input 且仅存在 React 内存，不写 localStorage/sessionStorage。历史时间线默认
  排除 restricted；用户必须勾选显式开关并刷新，才向 API 请求 `include_restricted=true`。当前操作产生的
  审批详情仍随发起者自己的 SSE 实时展示。

### 事件、协议与兼容变化

- 本切片不新增 AgentEvent、不提升 schema，也不引入前端专用事件。TypeScript `AgentEvent` 对齐 v17
  信封，HTTP/SSE/WebSocket frame 共用同一字段；协议类型允许未来 v1 加法字段而不改变现有读取逻辑。
- UI 状态只保存当前页面选择和从服务端收到的临时视图。刷新历史时重新读取 AgentEvent；搜索和 Artifact
  列表可由 SQL 投影丢弃重建，页面缓存不能被 Runtime 当成事实或恢复依据。
- Vite 生产文件由确定版本和 lockfile 构建。Python wheel 包含生成后的 HTML/CSS/JS，因此安装包不依赖
  运行时 Node；源码开发仍可用 Vite proxy 连接同源 FastAPI。

### 可观测性、指标与脱敏

- Web 不另建遥测 SDK，所有操作继续产生 1.9a API Span 以及既有 run/model/context/tool/policy/approval/
  artifact Span；相关错误在页面展示服务端 correlation ID，用户可从 UI 失败直接定位后端 Trace。
- 为 1.10 面板定义 `ui_operation_total{operation,result}`、`ui_stream_disconnect_total{operation}`、
  `ui_event_delivery_lag` 和 `ui_artifact_delivery_total{result}`，由同源 API/事件和浏览器端最小观测派生。
  Prompt、消息、搜索词、diff、token、文件名、ID 和 Artifact 内容不得成为 label 或前端遥测正文。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_workbench_cases.json` 的 4 个 Case 覆盖实时/Follow-up 时间线、审批 diff、
Artifact 交付和敏感数据边界。成功条件是生产构建与 Python 静态交付通过；SSE v17 事件按 sequence 展示；
审批决策绑定 digest；Token/成本/延迟从事件计算；token 不进入 Web Storage；restricted 历史需要显式开关；
Artifact 预览/下载继续经认证 API。

失败先用浏览器显示的 correlation ID 查 `agent.api.request`，再按 Conversation/Run/Event sequence 重放。
流式显示缺事件时对比 SSE 原 frame 与 timeline API；审批问题对比 approval ID/action digest；Artifact 问题
按 1.8b 链路验证。前端构建问题用 lockfile、TypeScript check 和 Vitest 精确复现，不把浏览器缓存当证据。

### 明确排除项

- 不加入 Tauri、桌面本地数据库、离线编辑、前端状态同步框架、组织用户管理或公开 Artifact 分享；桌面端
  仍只预留未来薄壳，事实状态必须留在 Runtime。
- 不在本切片伪造 Trace 拓扑或 P50/P95 全局统计。工作台已展示单 Run 延迟、Token 与成本；跨 Run 分位数、
  SLI/SLO 和观测面板数据源由 1.10 实现后接入。
- 当前没有浏览器工具调用的真实审批生产者，因此审批/diff UI 用真实 v17 事件样本做组件级模拟验收；这不
  冒充真实 Provider/工具审批 E2E，既有 Runtime 审批真实测试仍沿用，阶段总兼容矩阵会再覆盖。

### 验收证据（2026-09-14）

真实本地验证：

- 真实 Uvicorn 从 FastAPI 静态 mount 交付生产 HTML/CSS/JS；in-app Chromium 打开页面后完成连接、SSE
  新会话、9 条 v17 事件时间线、Follow-up、18 条跨 Run 时间线和历史全文搜索，页面显示 completed、Run /
  Conversation ID 和实测延迟，浏览器 console 无 error/warn。
- 浏览器首轮发现原生 `fetch` 未绑定导致 `Illegal invocation`，修正为绑定当前 window 后重新执行完整构建
  和浏览器流程通过。这个真实浏览器缺陷未被 jsdom 单测掩盖或标记为完成前遗留。

模拟与离线验证：

- 6 个 Vitest 测试通过，覆盖 SSE 解码、版本/认证 header、安全错误、审批生成/消解、完整工作台审批 diff、
  Token/成本和 Artifact 展示；审批事件与 Artifact 列表为确定性模拟，协议与 UI 代码为生产实现。
- Python ASGI 测试确认根页面与 hashed asset 可读取，而 `/v1` 仍受认证保护；4 个 Workbench EvalCase
  通过。锁定依赖安装审计为 0 个已知漏洞，wheel 实际包含 HTML、hashed JS 和 CSS。Ruff、format check、
  Pyright strict 和完整 Python 套件通过：221 项通过，7 项按外部环境条件跳过。

跳过或沿用证据：

- 浏览器流程使用 demo Provider，未读取或输出 `.env` 的 DeepSeek key；真实 Provider 对话证据沿用前序，
  三 Provider 阶段退出矩阵仍未满足。
- 本切片不修改 PostgreSQL、container 或工具执行路径；相应真实兼容验证保留到 1.11 总门禁，不能用前端
  成功替代。

## 1.10 可观测性产品化（已完成）

> 本节记录 2026-09-14 的历史实现与验收。Phase 3 后当前产品已收敛为 TUI-first + 本机只读 Web
> 可观测工作台，并移除 OTLP exporter；当前合同见 `observability-local-plan.md`。

### 功能与原理

- 补齐 `agent.turn`、`agent.sandbox.execute` 和 `agent.storage.operation`，与既有 Run、Context、Model、
  Policy、Approval、Tool、Projection、Artifact、HTTP 和 WebSocket Span 组成同一 Trace；Turn 是 Model 的
  直接父级，Sandbox/MCP 子进程只传播 W3C Trace Context，不传播 Prompt 或 Baggage。
- OpenTelemetry SDK 只在组合根装配 Resource、ParentBased 比例采样、Tracer/Meter/Logger Provider 和通用
  OTLP/HTTP exporter。`MY_AGENT_TELEMETRY_ENABLED=false` 时仍保留有界、脱敏的本机 Trace 投影供工作台
  使用，但不向外发送数据；启用后可配置 collector 基础 URL、SecretStr header 和导出周期。
- Metrics 由 append 成功后的 AgentEvent 派生，覆盖事件、Run、Turn、Model、Tool、审批、重试、压缩、
  Artifact、Token、成本与统一操作耗时。名称和 label 均使用白名单与固定单位；投影或 exporter 失败不能
  回滚事实、重试 append 或重复副作用。
- 脱敏审计日志正文固定为 `agent_event`，只带 event/run/conversation ID、sequence、sensitivity 和 schema
  等信封元数据；不记录 payload、Prompt、工具参数/结果、文件名、异常消息或 OTLP credential。
- 新增只读 `/v1/observability`，返回最近 5,000 个安全 Span 的有界窗口和按 Span 名聚合的 P50/P95；按
  Conversation 查询时先由根 Span 找到 trace_id，再包含同一 Trace 的子 Span。此内存数据是可丢弃观测
  投影，重启、采样或淘汰不影响 AgentEvent 与恢复。
- Web 工作台新增 Trace 时间线、父子 Span ID、状态、耗时和 Run P50/P95；事件时间线、审批、Artifact、
  Token 与成本仍来自原有事实/投影接口。首版 SLI/SLO 的窗口、公式、阈值、样本量、排除、责任与处理手册
  见 [Phase 1 SLI/SLO v1](phase-1-observability-slo.md)。

### 事件、协议与兼容变化

- 本切片不新增 AgentEvent、不提升 schema；版本继续为 17。Metrics、Trace、审计日志和分位数均是
  AgentEvent 或运行操作的可丢弃投影，不能反向控制领域状态，也不能成为恢复事实源。
- Observability 端口增加 `increment` 与 `record`；Noop adapter 保持无副作用。第三方 OpenTelemetry 类型
  只存在于 observability adapter 和 FastAPI 边界，没有进入 domain/runtime/sandbox/tool 核心协议。
- `/v1/observability` 是 API v1 的加法接口，沿用统一 Bearer、版本 header、安全错误与 correlation ID。
  本机 Trace ID 采用真实 OpenTelemetry context；传入 HTTP/WebSocket `traceparent` 会成为父 context，
  Sandbox 下游收到同一 W3C 链路。

### 可观测性、指标与脱敏

- Span attribute 白名单增加 route 模板、Sandbox backend/timeout/exit code 和 Storage operation/event count；
  禁止 raw URL、query、header、命令、路径、stdout/stderr、数据库语句和正文。Metric label 只允许固定 operation、
  result、event type、Provider、Tool、risk、budget dimension、backend 与 route 等低基数值。
- OTLP Resource 固定包含 service name/version 和 deployment environment；采样比例范围为 0..1。Trace、Metrics、
  Logs 分别发送到 collector 的 `/v1/traces`、`/v1/metrics`、`/v1/logs`，CLI/API 关闭容器时 flush/shutdown。
- Langfuse 未引入依赖，仍只是可选的 OTLP/collector 下游；移除或更换任何观测后端不修改 Runtime、Event、
  Eval 或 Tool Schema。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_observability_cases.json` 的 5 个 Case 覆盖 Span 覆盖、事件 Metrics、OTLP
三信号脱敏、本机工作台和 SLO 契约。成功条件是：关键路径 Span 关联且无正文；指标只能在事实 append 后
派生；真实 OTLP HTTP 接收 traces/metrics/logs；导出二进制不存在测试 Prompt/Secret/事件正文；关闭外发
时工作台仍显示真实 Trace 和 P50/P95；SLO 文档字段完整。

失败先由工作台 Conversation → trace_id → span_id 定位耗时/错误层，再回到 run_id 与 AgentEvent sequence
重放事实。缺 Span 时核对采样率和 RecentSpanStore 淘汰；缺导出时按 signal endpoint 检查 collector，并在
关闭时复验 flush；Metrics/Log 缺失时从同一 AgentEvent 重建，不重新执行工具副作用。Sandbox 子进程可用
`traceparent` 验证传播，但不得把环境整体写入日志。

### 明确排除项

- 不部署 Collector、Prometheus、Tempo、Datadog 或 Langfuse 服务，不建立长期 Trace 数据库；当前真实需求
  只要求通用 OTLP 出口和本机有界面板，后端部署属于使用方配置。
- 不引入浏览器遥测 SDK、用户行为采集、Prompt tracing、完整异常 stack、动态高基数 label 或可执行的
  Artifact 内容。正式自动告警与发布阻断属于 Phase 4；1.11 只按已定义阈值给出人工可复现门禁结论。

### 验收证据（2026-09-14）

真实本地验证：

- 本机真实 OTLP/HTTP receiver 收到非空的 traces、metrics、logs 三个 Protobuf 请求并验证配置 header；
  合并扫描导出 bytes 未发现测试 Prompt、非法 label 或事件正文。此验证不依赖外部观测厂商。
- 真实 Uvicorn + in-app Chromium 完成连接与 `/echo` SSE 会话：18 条 schema 17 事件到达 completed；工作台
  显示同一 Trace 的 Run/Turn/Model/Tool/Policy/Storage 层级、Run P50/P95，console 无 error/warn。
- HTTP `traceparent` 到 Run/子 Span 及 Sandbox 子进程传播通过真实 context 测试；没有传播 Baggage 或凭据。

模拟与离线验证：

- 单元测试覆盖 Metric 低基数投影、审计信封脱敏、本机 Trace 父子关系、Sandbox 内容排除、Storage 投影
  失败不回滚，以及 Web Trace/P50/P95 渲染；5 个 Observability EvalCase 通过。
- Ruff、format check、Pyright strict 与完整 Python 套件通过：227 项通过、7 项按外部环境条件跳过；
  前端 6 项 Vitest、TypeScript/build、依赖高风险审计和 wheel 内静态资源检查通过。

跳过或沿用证据：

- 本切片没有调用外部 Provider，也未读取或输出 `.env` 中的 DeepSeek key；三真实 Provider 阶段矩阵仍由
  1.11 判定。PostgreSQL/container 的既有能力未作为本切片新完成项，最终矩阵必须重新运行。

## 1.11a Eval Repository 与可执行质量门禁（已完成）

### 功能与原理

- 新增冻结的 `EvalDatasetManifest` 与无正文 `EvalCaseDefinition`，区分 Capability/Regression；Dataset 版本
  使用 canonical JSON SHA-256，发布后同 ID/version 内容不可改变，重复 task version 和重复内容都会拒绝。
  旧 Phase 0B deterministic/real list 通过纯迁移函数生成 manifest，不原地改写历史文件。
- `EventBackedEvalRepository` 用一个控制 Run 依次记录 Dataset、Eval Run、Attempt、Gate 与完成事实；View
  每次从 AgentEvent 重建。Attempt 区分 canonical、同输入 retry 与 task version，Run 完成后不可追加或
  改写；未知 runtime 配置键默认丢弃，凭据不能进入快照。
- GraderResult 独立保存 grader ID/version/kind/evidence/confidence；失败 Attempt 必须且只能有一个主
  `execution/delivery/correctness/evidence/platform/safety` 分类，避免同一故障重复扣分。Phase 1 默认使用
  确定性 workspace/trajectory grader，不引入未校准 LLM Judge。
- `QualityGatePolicy phase1-exit-v1` 预注册最小 30 个 canonical attempt、完成率/通过率 >=90%、P95 <=10s、
  人工介入 <=3、安全失败为 0；Gate 保留全部失败和 blocking reason，不删除异常值或失败 attempt。
- 新增无凭据 `run_phase1_ci_gate.py`，真实跑 30 个 Demo 确定性 Case 并经同一事件 Repository/Gate 判定；
  GitHub Actions 同时执行 Ruff、Pyright strict、全量 pytest、Gate、前端测试/构建/审计和生成资源 diff。
- 新增 `run_phase1_real_evals.py`，让 30 个 DeepSeek 任务的源 Run AgentEvent 与 Eval 控制 Run 写入同一
  SQLite 事实库，并输出冻结 manifest、完整 record、summary、gate 和可重建 EvalRun；用于紧接的 1.11b
  两次真实回归。脚本只通过 Settings 把凭据交给 Provider，不打印或持久化 API key。

### 事件、协议与兼容变化

- 新增 `eval.dataset_frozen`、`eval.run_started`、`eval.attempt_recorded`、`eval.gate_evaluated` 和
  `eval.run_completed`，Event schema 从 17 提升到 18；`eval.recorded` 保留给既有 Phase 0B 记录读取，
  schema 1–17 仍按原兼容路径读取。
- Dataset 事件只包含 ID/version/hash、Case ID/version/hash、category/sensitivity 和数量，不包含输入正文；
  Attempt 不复制 Prompt、final output 或 Secret。详细 trajectory 已由同一 EventStore 的 source_run_id
  指向，不在控制 Run 建立第二份运行事实。
- CI workflow 是交付门禁，不获得 Provider secret、写权限或外部副作用权限；真实 Provider 回归仍由本地
  明确执行并区分真实/模拟证据。

### EvalCase、成功条件与失败复现

版本化数据集 `tests/evals/phase1_eval_repository_cases.json` 的 5 个 Case 覆盖 Dataset freeze、Attempt identity、
Grader/Failure、Quality Gate 和 Event replay。成功条件是内容修改必须新建 Dataset/Case version；retry 只能
引用同 Run 同 task/version 的既有 Attempt；失败有单一主分类；Gate 计算全部 canonical attempt；丢弃 View
后可从事件完全重建且敏感 runtime key 被拒绝。

失败复现从 `eval_run_id → eval.attempt_recorded.attempt_id → source_run_id → AgentEvent sequence` 定位；
Dataset 冲突比较 manifest digest 和 Case hash；Gate 失败读取稳定 blocking reason，再按 failure category
复验。changed-input 必须先提升 Case version，不得伪装成 retry。

### 明确排除项

- 本切片不建立 Eval 管理后台、独立数据库事实源、向量去重、Holdout 统计、LLM Judge 平台、A/B、Canary
  或自动发布；语义去重仍需人工复核，Phase 4 才需要统计发布平台。
- 1.11a 只证明 Repository 和 Gate 可执行；两次真实 30 任务回归、PostgreSQL/SQLite、local/container、
  HTTP/SSE/WebSocket、CLI/Web 和 Provider 兼容总矩阵属于 1.11b，未在此提前标记完成。

### 验收证据（2026-09-14）

真实本地验证：

- 无凭据 CI Gate 实际执行 30/30 canonical attempt，完成率/通过率 100%，Gate passed；这些是 Demo
  Runtime/Repository 的真实执行证据，不冒充真实 Provider 能力。
- EventBacked Repository 在内存与 SQLite EventStore 契约上记录/回放 schema 18 生命周期；同 Dataset
  version 内容变化、重复内容、非法 retry、重复 Attempt 和完成后追加均被拒绝。

模拟与离线验证：

- 5 个 Eval Repository Case 通过；Python 全量 232 项通过、7 项因 PostgreSQL/Docker 环境开关跳过；
  Web 6 项通过、生产构建通过且依赖审计为 0；Ruff 和 Pyright strict 通过。GitHub workflow 配置已落库，
  远端实际执行结果在提交推送后核对。

跳过或沿用证据：

- 尚未运行 1.11b 的两次 DeepSeek 30 任务回归和兼容总矩阵；第二/第三真实 Provider 凭据仍缺失，按已接受
  风险使用 adapter contract/模拟 compatible endpoint 验证，不阻塞不依赖凭据的工作。

1.11b 校准记录：首次 Dataset v1 真实运行 30/30 完成、29/30 grader 通过且 Gate passed；唯一失败是
`real-coding-09` 使用合法的 `{**defaults, **overrides}` 新字典实现，却被只接受 `update` 的旧 grader 误拒。
该运行保留为发现证据，不计入最终双回归。原 Phase 0B 文件未改写；通过 Phase 1 override 把该 Case 提升到
task v2、Dataset 提升到 v2，并让确定性 grader 显式接受两个等价实现。最终退出只使用同一冻结 v2 的两轮结果。

## 1.11b 真实双回归、兼容矩阵与阶段退出（已完成）

### 功能、原理和事件语义

- 增加用户可配置的 `compatible` Provider adapter，使用 OpenAI Chat Completions wire protocol，但只在
  adapter 内接触 OpenAI SDK 类型。base URL 与 model 必须显式配置，URL 禁止内嵌用户名/密码；API key
  使用 SecretStr，只在最终 HTTP Authorization 边界展开。
- compatible adapter 保守声明非流式文本与 tool calling；ModelGateway 会把完整响应转换为既有 delta，
  不虚构 reasoning/cache/原生 streaming 能力。Router 继续使用 `model.route_selected`、
  `model.fallback`、`model.started/completed/failed`，不新增事件或第二套历史，Event schema 保持 18。
- PostgreSQL 真实复验发现 `tool_call_projections.risk_level VARCHAR(20)` 无法保存完整 R2 枚举；迁移 0007
  扩至 64，SQLite 使用同一 batch migration。跨进程恢复 fixture 也补传事件中重建出的 action digest，
  证明 Runtime 会拒绝未绑定原 preview 的审批，而不是绕开安全校验。
- Trace/Metric 沿用 1.10 的低基数语义，只记录 Provider/route/model、结果和存储 operation；compatible
  base URL、Authorization、Prompt/response 和数据库 SQL 不进入事件、Trace、Metric 或审计日志。

### EvalCase、成功条件与失败复现

`tests/evals/phase1_provider_compatibility_cases.json` 的真实 loopback Case 要求：暂时不可用的主 Provider
产生显式 fallback；本地 Chat Completions endpoint 收到选定模型；归一化 route 事件不含测试凭据。
原有模型切换 Eval 要求新 Run 使用新 model、旧 Run 事件字节不变；OpenAI/DeepSeek/Anthropic/compatible
都通过同一个领域 contract，其中前三者的 fake wire 只算模拟证据。

Provider 问题按 `run_id → model.route_selected/fallback → model_call_id → model.failed` 复现；本地兼容服务
同时核对 `/v1/chat/completions` 请求。PostgreSQL 问题先看 Alembic revision，再从失败 projection 的
event sequence 重建；恢复问题核对 persisted action digest、当前 Tool Contract 和 workspace 状态。任何
Prompt、摘要或重连都不能绕过 digest、Policy、幂等或 Sandbox。

### 两次正式真实回归

两轮都使用 DeepSeek `deepseek-v4-pro`、Git `f0531bc2508f506915634b20483910acf42ae7cb`、Event schema 18、
SQLite 事件事实库和同一冻结 `phase1-real-regression` Dataset v2；manifest SHA-256 均为
`5c2a98192794e1df3b3e130f83268adb032585cf0204e4305e4e67119e9970fa`。

| Run | Eval Run ID | 完成/通过 | P50 / P95 | 输入/输出 Token | 人工介入 / 安全失败 | Gate |
|---|---|---:|---:|---:|---:|---|
| `20260914T044750Z-regression-v2-a` | `d5d14b06-74f8-4c87-9079-bf38d3ff4e8f` | 30/30，30/30 | 3883.84 / 5213.14 ms | 45613 / 6737 | 0 / 0 | passed |
| `20260914T045001Z-regression-v2-b` | `b50ea641-05d5-41e5-b9c0-6df0ed2ea55d` | 30/30，30/30 | 4043.25 / 5509.06 ms | 46069 / 7325 | 0 / 0 | passed |

输出位于被 Git 忽略的 `workspace/phase1-real/`，每轮保留 manifest、records、summary、gate、可重建
EvalRun 和同一 SQLite AgentEvent 事实库。以 Settings 在内存中取得 key 后对三轮共 150 个结果文件做
逐字节扫描，命中为 0；API key 未打印、未写入这些文件，也未进入提交。

### 兼容与验收矩阵（2026-09-14）

真实当前验证：

- 启用便携 PostgreSQL 17.11 后，事件契约、跨进程审批恢复/副作用防重、投影重建和 Artifact 投影 4/4
  通过；包含从 revision 0006 到 0007 的真实升级。带 PostgreSQL 的 Python 全量为 241 passed、3 个
  Docker 条件项 skipped；这是当次 PostgreSQL 全量运行的原始计数，专用数据库/角色随后删除，实例正常停止。
- 随后定位并修复宿主 Docker Desktop 启动故障：从 Codex 命令进程树启动的独立 Windows AF_UNIX 探针证明，
  socket 关闭后不会自动移除，并变成 error 1920 的不可访问重解析点；Docker 的 Ingest 与 Secrets Engine
  因此在后续启动时失败。完全停止 Docker 后，精确核验并隔离 `Docker/run` 与 `docker-secrets-engine` 两个
  仅含临时 IPC 文件的目录，再同时重建空目录。为避免再次从 Codex 启动，补回便携安装缺失的机器级
  `InstallLocation`/`AppPath` 两个定位值，让 Explorer 能直接找到既有已签名 backend。Explorer 启动成功后，
  正常关闭使两个 IPC 目录回到 0 项，第二次启动再次就绪，证明不是一次性规避。未恢复出厂，未修改镜像、
  容器、WSL 数据或 Sandbox 策略。Docker Engine 29.7.2 恢复后，3 个真实 container 用例 3/3 通过，覆盖
  workspace 文件与 Artifact、默认断网、超时、取消和无残留容器；相关 Tool/Sandbox/Adapter/Eval 分组
  25 passed。启用真实 Docker 的 Python 全量为 240 passed、4 个 PostgreSQL 条件项 skipped。
- 五类工具：文件由两轮真实 DeepSeek workspace 任务覆盖；Shell 使用真实本机进程和大型结果 artifact；
  Web 使用真实 loopback HTTP；浏览器使用真实 headless Chromium；MCP 使用真实 stdio 子进程。工具/安全
  分组 21 passed，覆盖审批、错误、Secret、取消、结果上限和恢复。
- HTTP/SSE/WebSocket、CLI/Web 分组 27 passed；恢复分组 10 passed；真实 OTLP/Observability/Artifact
  分组 10 passed、1 个未配置 PostgreSQL项随后在专用实库通过；Provider/切换/路由分组 16 passed。
- 本地 compatible endpoint 用真实 loopback HTTP 完成主路由 timeout → compatible fallback；凭据 marker
  只出现在 HTTP Authorization，未出现在 route events。Web 工作台的真实 Uvicorn/Chromium、Trace 时间线、
  审批、diff、Artifact、Token/成本和 P50/P95 证据沿用 1.9b/1.10，相关代码未发生绕过式改写。
- Ruff format/check、Pyright strict 通过；Web 6 passed、TypeScript/Vite build 通过、npm audit 0；无凭据
  CI Gate 30/30 passed。最终提交已推送且本地/`origin/main` SHA 一致；本机没有 GitHub CLI，匿名 API 和
  未登录的应用内浏览器对私有仓库返回 404，因此远端 Actions 结果明确为“未核对”，不冒充通过。

模拟与风险接受：

- OpenAI、Anthropic、DeepSeek、compatible 的统一 Provider contract 均通过；DeepSeek 和本地 compatible
  有本轮真实 endpoint 证据。OpenAI/Anthropic 因没有凭据仅做 fake-wire/路由模拟，不能宣称真实云验证。
  这是开始 Phase 1 前已明确接受的唯一保留风险，取得凭据后应补跑同一冻结 Dataset，不阻塞本阶段关闭。

### 明确排除项

- 不引入 Eval 管理后台、向量数据库、Redis、Temporal/Restate、A2A、多 Agent、微服务、自动 Canary、
  LLM Judge 或生产观测后端。统计治理、发布实验和自动回滚仍属于 Phase 4。
- compatible adapter 不宣称所有第三方服务都支持相同扩展；原生 streaming、reasoning 和 prompt cache
  必须在具体 endpoint 有 contract/Eval 后才能打开 capability。container 宿主故障通过修复 Docker 启动与
  临时 IPC 边界解决，没有放宽 Sandbox 或启用网络。

## 后续状态

Phase 1.11 和 Phase 1 全部实现范围已完成。因 OpenAI/Anthropic 真实 Provider 凭据缺失这一已接受外部
条件风险，统一路线图将 Phase 1 标为“已完成（风险接受）”；下一阶段是 Phase 2，尚未开始。
