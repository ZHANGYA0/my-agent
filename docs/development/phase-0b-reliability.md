# Phase 0B 可靠性基础能力记录

最近更新：2026-09-07

本文记录已经落地的可靠性专项，不表示 Phase 0B 或“每天可用的单 Agent”阶段已经完成。

## 上下文与压缩

- `HeuristicTokenEstimator` 统一估算指令、工具 Schema 和对话项 Token。
- 压缩阈值和保留最近项数可通过环境配置。
- Runtime 在模型轮次前自动触发压缩；失败时保留完整上下文并写入失败事件。
- `context.compacted` 保存输入项范围、触发阈值、压缩前后估算、压缩器与模型、Prompt 版本、
  结构化摘要、替换项和验证结果。
- Reducer 应用压缩事件，因此进程重启后的模型上下文与压缩后上下文一致。
- 建立压缩回归集和事实保留率、指令保留率指标；当前固定回归集两项指标均为 100%。

## Provider 可靠性

- `ModelGateway` 统一提供最大尝试次数、指数退避、单次超时和每分钟客户端限流。
- 错误被分类为限流、超时、临时、认证、非法请求和致命错误。
- 只重试可恢复错误；`model.failed` 记录分类、可重试性和实际尝试次数。

## 工具可靠性

- 注册时校验工具 JSON Schema 自身是否合法。
- 策略判断和工具执行前均校验调用参数，非法参数形成可回填给模型的 `tool.failed`。
- 每次工具调用使用稳定的 `<run_id>:<call_id>` 幂等键，并传入可信执行上下文。
- 恢复时，支持幂等的副作用工具可使用原键安全重试；不支持幂等的工具会阻止重复执行并返回
  `duplicate_execution_suppressed`，由模型或人工处理不确定结果。
- 增加 HTTP 和 CLI `recover` 入口，能够继续非终态持久化 run。

## 最小可观测基座（0B.1）

- 核心 Runtime 只依赖项目自有 `Observability` Protocol，默认使用 `NoopObservability`；
  OpenTelemetry 类型只存在于 adapter 和 composition root。
- 首版只建立 `agent.run`、`agent.model.generate`、`agent.tool.execute` 三类 Span；模型 Span 使用
  持久化在 `turn.started` 事件中的 `turn_id`，工具 Span 使用模型提供的 `tool_call_id`。
- 三类 Span 使用 `run_id` 关联并保持父子 Trace；暂停、恢复和失败仍由 AgentEvent 决定，Telemetry
  不能控制 Runtime 状态。
- Attribute 使用白名单。Prompt、Instructions、工具参数/结果、异常消息和 stacktrace 默认丢弃；
  错误只记录类型，避免敏感正文进入观测后端。
- `MY_AGENT_TELEMETRY_ENABLED=false` 是默认值；启用后连接应用宿主配置的 OpenTelemetry Tracer。
  OTLP、Collector、Langfuse、Metrics 和 Dashboard 留到 Phase 1。
- 使用 OpenTelemetry SDK 内存 exporter 验证 Span 名称、父子关系、run/turn/tool 关联和内容脱敏。

## 最小评测基座（0B.2）

- 增加版本化 `DeterministicEvalCase` 和自包含 `EvalRecord`，记录 task/version、attempt、run、配置快照、
  完整 trajectory、最终状态、Token、延迟、人工介入和 grader 证据。
- `DeterministicEvalRunner` 只提供顺序执行、精确输出/状态/必需事件检查和 NDJSON 导出；不提前建设
  Eval 数据库、统计平台或发布门禁。
- 同一 Case 重试保持 task/version 不变，但生成新的 attempt/run ID，避免把 retry 当成 changed-input。
- 完全离线任务已从 10 个扩展为 30 个，验证无工具和 Echo 工具两条路径，并汇总全部尝试、通过率、
  P50/P95、Token 和人工介入；它们只验证 Runtime 与 Eval 链路，不能代表真实 Agent 能力。全部通过。
- 本次合成集结果为 30/30、通过率 100%、P50 0.37 ms、P95 0.80 ms、0 次人工介入；DemoProvider 不产生
  真实 Token/成本，因此两项为 0，不能与云模型性能或成本比较。原始 NDJSON 和 summary 默认导出到
  `workspace/phase0b-eval/`。

## 数据库

- 使用内置 Alembic revision 管理 schema，不再依赖应用层 `create_all`。
- 旧 0.1 数据库可被识别并登记为初始 revision，不重复建表。
- PostgreSQL 对同一 run 使用事务级 advisory lock，原子分配 sequence；唯一约束冲突统一转为
  `ConcurrencyError`。
- 在 Windows 上使用 PostgreSQL 17.11 真实进程验证 migration、读写顺序和 stale writer 冲突。
- 两个独立 Python 进程完成“R2 工具暂停审批 → 进程退出 → 新进程批准并恢复”，副作用 marker 只写一次。
- 另一条故障注入在 `tool.started` 后退出；新进程恢复时产生 `duplicate_execution_suppressed`，没有再次
  执行不可幂等副作用。

## 容器 Sandbox（0B.5）

- 增加 `DockerContainerSandbox`，与 `LocalProcessSandbox` 实现同一 `SandboxBackend`，composition root
  通过 `MY_AGENT_SANDBOX_BACKEND` 切换，核心 Runtime 无需修改。
- 容器使用非 root UID/GID、只读根文件系统、临时 `/tmp`、drop all capabilities、
  `no-new-privileges`、默认断网和显式 Docker network allowlist。
- 固定限制 1 CPU、256 MiB 内存和 128 个进程；Runtime 继续施加每次命令超时。超时或取消会强制删除
  容器。
- 只挂载 workspace；容器内文件修改直接形成宿主可读取的 artifact。真实 Docker 测试覆盖命令、文件、
  网络阻断、超时、取消和无残留容器。
- 当前 network allowlist 是 Docker network 名称级，不是域名代理；workspace 也尚无独立磁盘配额和
  artifact manifest。这两项按路线图留到 Phase 1 产品化。

## 验证结果（2026-09-07）

- 在真实 PostgreSQL 和 Docker 环境启用集成测试后，38 项测试通过。
- Ruff 检查通过。
- Pyright strict 检查通过。
- 新增专项覆盖：压缩事件与重放、压缩回归指标、Provider 重试与错误分类、工具参数拦截、
  副作用恢复防重、Alembic revision、真实 PostgreSQL 跨进程恢复和真实容器隔离。

## Provider 验证（0B.3，临时风险接受）

- 增加 Anthropic Messages API adapter；OpenAI、DeepSeek、Anthropic 使用同一 `ModelProvider` contract
  归一化 ToolCall 和 TokenUsage，离线契约测试已通过。
- OpenAI Agents SDK 对照 runner 输出普通 JSON，记录 task/config、trajectory、最终输出、耗时、Token
  和人工介入，避免直接比较两套不同 Trace。
- 使用本机 `.env` 中已有凭据完成 DeepSeek `deepseek-v4-pro` 真实文本和真实工具调用验证；响应正文和
  凭据未写入报告或日志。
- 用户明确同意暂时使用合成 Provider。项目复用现有 `DemoProvider` 作为临时替身并纳入 contract/Eval，
  不新增重复的假 adapter，也不把合成结果标为真实模型能力。
- OpenAI、Anthropic 未配置凭据，因此三真实 Provider 和实际 SDK 配对报告尚未完成；该差距作为显式
  风险接受继续保留，取得凭据后必须替换合成证据，而不是改写历史结论。

## 本机验证环境

- PostgreSQL：17.11，便携程序 `D:\AgentRuntime\PostgreSQL\portable\pgsql`，数据
  `D:\AgentRuntime\PostgreSQL\data`，只监听 `127.0.0.1:5432`，未创建 Windows 服务。
- Docker Desktop：4.88.1，当前用户模式；程序 `D:\AgentRuntime\Docker\app`，WSL 主盘和容器数据盘
  位于 `D:\AgentRuntime\Docker\wsl`。既有 Ubuntu WSL 未移动、未修改。
- 曾尝试按用户偏好写入 `D:\Program Files`，但当前非管理员账户被目录 ACL 拒绝，因此回退到上述 D 盘
  位置。Docker Desktop 在大型企业环境可能要求商业订阅，安装成功不代表组织授权结论。

## 尚未满足的阶段边界

三真实 Provider、实际 SDK 配对报告和 30 个真实任务仍未满足。真实 PostgreSQL 跨进程恢复、容器
Sandbox、三类 adapter 替换链路和 30 个合成任务已经完成。Phase 0B 仍保持“进行中”，完整状态以
[项目路线图](roadmap.md)为准。
