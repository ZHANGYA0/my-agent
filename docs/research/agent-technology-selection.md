# 通用个人 Agent：前期技术调研与选型建议

> 调研日期：2026-08-25
> 项目阶段：0 → 1，当前代码库为空
> 目标：个人开发、长期演进、模型无关、默认安全、可学习、可扩展的通用 Agent

## 1. 结论先行

建议不要把 LangChain、LangGraph、Pi 或 Hermes 中的任何一个直接当成“整个产品架构”。它们解决的是不同层的问题。

第一版推荐：

- 主语言：Python 3.12+（推荐 3.13），使用 `uv` 管理项目和依赖；核心代码启用完整类型标注、Pydantic strict mode 与 Pyright strict mode。
- Agent 运行时：自行实现 Agent loop、状态机、事件日志、上下文、记忆、工具执行、权限、恢复和停止策略；不以任何第三方 Agent SDK 作为核心运行时。
- 架构形态：首版采用高内聚、低耦合的模块化单体；每个模块拥有自己的领域模型和规则，只通过稳定 Protocol、版本化事件或 DTO 交互，支持单模块替换、升级、回滚和独立测试。
- LLM 接入：把成熟模型当作可替换的推理引擎，通过项目自有 `ModelProvider` 协议接入 OpenAI、Anthropic、Google、OpenRouter 和本地 OpenAI-compatible 服务。各厂商官方 SDK 只存在于 provider adapter 内。
- 对照组：OpenAI Agents SDK 放在独立 `baselines/openai_agents/` 中；使用相同模型、提示词、工具、环境和预算与自研 Runtime 做成对评测，不进入产品核心依赖。
- 工具协议：自研 Tool Runtime + MCP 客户端；Agent Skills 作为过程知识标准。A2A 只预留边界，首版不实现。
- 数据与状态：PostgreSQL 保存 append-only events、状态投影、会话、工具调用、审批、记忆和评测数据；SQLAlchemy 2 + Alembic 管理数据访问和迁移。单机实验可提供 SQLite backend，但不改变领域模型。
- 运行安全：所有工具先经过自研 Policy Engine；写文件、执行命令、发消息、支付等按风险分级；代码执行默认进入独立沙箱或 worker。
- 服务接口：FastAPI + Uvicorn 提供 HTTP/SSE/WebSocket 边界；核心 Runtime 不依赖 FastAPI。
- UI：React + Vite，桌面端可用 Tauri；前后端只依赖项目自有事件协议。
- 可观测性：OpenTelemetry + 自有事件日志；每个 run、turn、model call、tool call、approval 都可以追踪和回放。
- 评测：从第一周开始建设真实任务集、确定性结果检查和完整 trajectory 回放；所有 Runtime、prompt、tool 和 model 变更都通过成对评测验证。
- 持久运行：MVP 使用 PostgreSQL 事件日志 + checkpoint + worker；确实出现跨小时/跨天和复杂定时/补偿需求后，再评估 Temporal、Restate 等 durable runtime。

核心策略可以概括为：**成熟 LLM 提供智能上限，自研 Agent Runtime 掌握自主性、可控性、可靠性和产品体验；第三方 Agent SDK 只做参考与对照。**

## 2. 先定义“最好用”

“通用”不能等于无限堆功能。对个人 Agent，更有价值的北极星指标是：

1. 完成率：是否真正改变了外部世界并达到目标，而不只是给出看似合理的回复。
2. 可控性：用户能随时查看进度、打断、纠偏、撤销或拒绝高风险动作。
3. 连续性：重启、断网、换设备后仍可继续；不会重复发送邮件、重复支付或重复写入。
4. 个性化：能记住稳定偏好和长期项目，但每条记忆可查看、纠正、删除并追溯来源。
5. 速度和成本：按任务难度路由模型，能并行的工具并行执行，避免无意义的多 Agent 对话。
6. 扩展性：工具、技能、模型、界面和执行环境都能独立替换。
7. 安全性：模型被提示注入后，损害范围仍被权限和隔离边界限制。

框架只是这些指标的实现手段，不是产品优势本身。

## 3. 框架不是同一类东西

| 名称 | 本质定位 | 最适合 | 不适合直接承担 |
|---|---|---|---|
| LangChain | 高层 Agent 与模型/工具集成库 | 生态调研、独立数据连接实验 | 进入自研 Runtime 核心依赖 |
| LangGraph | 低层、有状态、可持久的图编排运行时 | 对照复杂 workflow、研究 checkpoint/HITL | 代替自研开放式 Agent loop |
| Pi Agent Core | 很薄的 TS Agent loop、状态和事件流 | 阅读事件粒度、steering、context transform 设计 | 作为 Python 主栈的运行时依赖 |
| Hermes Agent | 已经成型的个人 Agent 产品 | 产品功能、记忆、skills 和交互标杆 | 作为核心 SDK 或直接 fork 起步 |
| OpenAI Agents SDK | 少量核心原语的 Agent runtime | 主要对照组；验证 loop、工具、handoff、session、trace | 承载自研 Agent 的核心状态与行为语义 |
| PydanticAI | Python-first、类型化 Agent 框架 | Python 生态参考和可选次级对照组 | 代替自研 Runtime、上下文和记忆层 |
| Mastra | TS 全栈 Agent 框架 | 研究 workflow、memory、eval、observability 产品组合 | Python 自研内核的直接依赖 |
| Microsoft Agent Framework | 企业 Agent + graph workflow | 研究企业编排和连接器 | 个人项目的默认运行时 |

### 3.1 LangChain / LangGraph

LangChain 1.x 的 `create_agent` 本身构建在 LangGraph 上；官方对二者的定位也很明确：LangChain 是更高层的预制 Agent，LangGraph 是面向长时间、有状态执行的低层编排层。LangGraph 的核心价值是 durable execution、streaming、human-in-the-loop 和 persistence，而不是让一个基础 tool-calling loop 写得更短。

判断：

- LangChain：只用于实验或独立数据连接，不让项目领域对象继承它的 message、tool、memory 类型。
- LangGraph：作为复杂 workflow 的参考或成对实验对象，首版不进入产品运行路径。
- 当未来出现大量固定状态机时，先评估是否复用其思想或以隔离适配器接入；不能让它改变核心事件协议。

### 3.2 Pi Agent Core / Pi AI

Pi 的优势是小而透明。其核心明确提供：状态化 Agent、tool loop、流式事件、并行/串行工具执行、上下文转换、steering、follow-up 和中止控制。`pi-ai` 对模型供应商、认证、reasoning、成本和跨供应商 handoff 的统一也很有参考价值。

局限也同样明确：Pi 官方说明默认以启动它的用户权限运行，不自带文件、进程、网络或凭据权限系统，需要外部容器或沙箱补齐。它更像优秀的 Agent harness 零件，而不是完整平台。

判断：

- 把 Pi 作为内核设计的“可读参考实现”，不作为运行时依赖。
- 尤其借鉴它的事件粒度、steering/follow-up 语义、context transform 和 provider normalization。
- 将值得吸收的设计重新表达为 Python 领域协议和测试，不直接复制其 TypeScript 类型体系。

### 3.3 Hermes Agent

Hermes 是本项目最值得研究的产品标杆之一。它已经覆盖了多模型、多消息平台、SQLite + FTS5 会话搜索、短期压缩、长期记忆、Agent Skills、自我改进、定时任务、MCP、子 Agent 和多种 terminal backend。

值得学习：

- 把事实记忆和过程技能分开。
- 技能渐进式加载，避免所有知识常驻上下文。
- 记忆/技能写入提供 staging、diff、approve/reject。
- 会话全文使用 FTS5 按需搜索，而不是把全部历史压进向量库。
- CLI、消息平台、定时任务共用一个核心 Agent。
- 用户可以随时 interrupt、retry、undo、切模型。

不建议直接作为核心依赖或直接 fork 起步的原因：

- 它首先是完整产品，不是稳定的小型框架 API。
- 官方架构仍有较大的同步核心文件，provider、prompt、tool dispatch、compression 和 persistence 集中在 `AIAgent` 周围。
- 直接 fork 能很快得到大量功能，但后续很容易变成持续追赶上游的大型二次开发。

除非目标改成“用最短时间得到一个可用的 Hermes 衍生版”，否则应学习设计而不是继承代码结构。

### 3.4 OpenAI Agents SDK

OpenAI Agents SDK 已提供 Agent loop、工具调用与结果回填、handoff、guardrails、approval、RunState、sessions、tracing 和上下文压缩等基础能力。SDK 源码可以阅读，但 OpenAI 模型、托管工具和 opaque compaction 的服务端语义不完全透明。

本项目不采用它作为第一版运行时，而是把它作为主要对照组：

- 放在独立 `baselines/openai_agents/`，不能被 `src/my_agent/runtime/` 导入。
- 与自研 Runtime 使用相同模型、系统提示词、工具 schema、初始环境、预算和成功标准。
- 分别记录最终正确性、工具轨迹、循环次数、上下文保持、恢复能力、token、成本和延迟。
- 研究其成熟设计和失败处理，但将有价值的能力重新实现为自有 Python 协议。
- OpenAI 官方 API SDK 可以在 `providers/openai.py` 内使用；这与采用 OpenAI Agents SDK 作为运行时是两件事。

### 3.5 PydanticAI

PydanticAI 与本项目同属 Python 生态，类型化输入输出、工具、MCP 和 durable execution 设计值得研究。但“使用 Pydantic”与“使用 PydanticAI Runtime”必须分开：

- 核心领域模型和边界校验使用 Pydantic v2。
- Agent loop、上下文、记忆、工具调度和状态恢复自行实现。
- PydanticAI 仅作为参考或次级对照组，不让其 Agent、message、result 类型进入数据库和核心接口。
- 前端通过版本化 JSON Schema 与事件协议接入，不要求前后端共享同一种语言。

## 4. 推荐的总体架构

```mermaid
flowchart TB
    UI[Web / Tauri Desktop / CLI / IM Connectors]
    API[FastAPI Gateway + Auth + Streaming]
    RUNTIME[Self-developed Agent Runtime]
    EVENTS[Event Log + State Projection]
    SCHED[Task / Subagent Scheduler]
    CTX[Context Engine]
    POLICY[Policy & Approval Engine]
    TOOLS[Tool Registry + Executor]
    MCP[MCP Clients]
    SANDBOX[Sandbox Backends]
    MEMORY[Memory & Skill Service]
    STORE[(PostgreSQL)]
    SEARCH[Text / Semantic Retrieval]
    ART[(Artifact Store)]
    MODELS[Model Gateway]
    PROVIDERS[OpenAI / Anthropic / Google / Local]
    OBS[OpenTelemetry + Eval Harness]

    UI --> API --> RUNTIME
    RUNTIME --> EVENTS --> STORE
    RUNTIME --> SCHED
    RUNTIME --> CTX
    RUNTIME --> POLICY --> TOOLS
    TOOLS --> MCP
    TOOLS --> SANDBOX
    CTX --> MEMORY --> STORE
    MEMORY --> SEARCH
    SANDBOX --> ART
    RUNTIME --> MODELS --> PROVIDERS
    RUNTIME --> OBS
    TOOLS --> OBS
    EVENTS --> OBS
```

### 4.1 必须自己拥有的接口

以下接口由项目自己定义，不继承任何 Agent 框架类型：

```python
from collections.abc import AsyncIterator
from typing import Protocol


class AgentRuntime(Protocol):
    def start(self, input: RunInput) -> AsyncIterator[AgentEvent]: ...

    def resume(
        self,
        checkpoint: RunCheckpoint,
        decision: ApprovalDecision | None = None,
    ) -> AsyncIterator[AgentEvent]: ...

    async def steer(self, run_id: str, input: UserInput) -> None: ...

    async def cancel(self, run_id: str) -> None: ...


class ModelProvider(Protocol):
    async def generate(self, request: ModelRequest) -> ModelResponse: ...

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]: ...

    async def count_tokens(self, request: ModelRequest) -> int: ...

    def capabilities(self) -> ModelCapabilities: ...
```

项目事件至少包括：

- `run.started | run.paused | run.completed | run.failed | run.cancelled`
- `turn.started | turn.completed`
- `message.delta | message.completed`
- `model.started | model.completed | model.failed`
- `tool.proposed | tool.approval_required | tool.started | tool.progress | tool.completed | tool.failed`
- `artifact.created`
- `memory.proposed | memory.approved | memory.rejected`
- `subtask.started | subtask.completed`

事件需要：单调序号、run/turn/tool call ID、时间、父事件、幂等键、schema version 和敏感级别。事件先持久化，再投影出当前状态；UI、恢复、审计和评测都使用同一事实来源。

`ModelProvider` 只表达项目需要的最小公共语义。厂商专属 reasoning、prompt caching、computer use 等能力通过显式 capability 和 extension 字段暴露，不能污染通用事件和状态模型。

### 4.2 Agent loop

首版自行实现一个高质量主 Agent loop：

1. 组装最小上下文。
2. 选择模型及 reasoning budget。
3. 调用模型。
4. 校验工具参数。
5. 经过 policy / approval。
6. 执行工具并持久化结果。
7. 根据停止条件继续、暂停或完成。

每次状态变化都写入事件日志。模型只能提出动作，Tool Runtime 和 Policy Engine 才有权执行副作用。循环必须具备最大 turn、token、时间和费用预算，并能识别重复工具调用、无进展循环、取消、超时和不可恢复错误。

多 Agent 不应是默认模式。只有满足以下条件之一才创建 subtask：上下文天然独立、工具权限不同、任务可并行、需要不同模型，或需要独立结果验证。简单角色扮演式“多个 Agent 互相聊天”通常只会增加成本、延迟和故障面。

### 4.3 上下文与记忆

建议采用四层记忆，而不是一个笼统的 vector memory：

| 层 | 内容 | 默认检索方式 | 写入策略 |
|---|---|---|---|
| Working | 当前任务消息、计划、工具结果 | 直接上下文 + 压缩 | 每次运行自动 |
| Episodic | 过去会话、事件、产物、任务结果 | PostgreSQL 全文检索 + 元数据过滤，必要时语义检索 | append-only |
| Semantic | 用户偏好、实体、项目事实 | 小型结构化记录 + provenance | 建议/审批/冲突合并 |
| Procedural | 可重复流程、脚本、模板 | Agent Skills 渐进加载 | 生成 diff，默认审批后生效 |

原则：

- 原始事件和会话永不被“摘要替代”；压缩状态只是可重新生成的派生数据。
- 自研透明 `ContextCompactor`：保存压缩输入、模型、提示词版本、结构化输出、校验结果和被舍弃信息；默认输出 goal、constraints、decisions、completed steps、tool results、artifacts、open questions 和 next actions。
- `responses.compact` 等供应商不透明压缩只能作为可选实验能力，不能成为状态恢复和跨模型迁移的唯一来源。
- 每条长期记忆记录来源、置信度、创建时间、最后确认时间和作用域。
- 支持纠正、遗忘、过期、冲突和导出。
- 先用 PostgreSQL 全文检索和元数据过滤；只有真实评测证明召回不足时再加 embedding/向量索引。
- 记忆写入和技能自修改默认进入待审批区，自我改进不能绕过代码测试和权限边界。

### 4.4 工具、权限与沙箱

工具定义至少要包含：输入/输出 schema、side-effect 类型、资源作用域、幂等策略、超时、并发限制、可重试性和风险级别。

推荐风险级别：

- R0：纯读取，且不接触秘密，可自动执行。
- R1：受限写入、可轻易撤销，可按会话授权。
- R2：外部通信、提交代码、删除、安装软件、访问敏感数据，逐次审批或精细规则。
- R3：支付、生产发布、权限变更、不可逆删除，强制明确审批和二次确认。

关键安全原则：

- Policy Engine 在工具执行边界做确定性校验，不能只靠 system prompt。
- 子 Agent 只获得完成任务所需的最小权限，不能自动继承主 Agent 全部凭据。
- 凭据通过 capability token/secret reference 注入，永不进入模型上下文和普通日志。
- 网络采用域名 allowlist；文件系统采用 workspace mount；进程采用 CPU、内存、时间和输出上限。
- 高风险操作必须有 preview/diff，审批的是“具体动作与参数”，不是模糊的工具名称。
- 用幂等键保护发消息、创建日程、支付、工单等副作用。

Human approval 不是完整安全边界。高频弹窗会产生审批疲劳；更可靠的方向是先通过隔离和最小权限限制 blast radius，再对少量高风险动作请求审批。

### 4.5 持久化与 durable execution

MVP：

- PostgreSQL 保存 append-only events、run projections、messages、tool calls、approvals、memory、skill metadata 和 eval records。
- SQLAlchemy 2 负责 repository 实现，Alembic 管理显式迁移；领域层不直接持有 ORM model。
- 每个有副作用的 tool call 在执行前写 intent，执行后写 result。
- checkpoint 只引用事件序号，不复制不可追踪的整段状态。
- 所有恢复逻辑以“已经产生的副作用不得重复”为第一原则。
- MVP worker 可以使用 PostgreSQL lease/queue 表实现；Redis 只在确实需要缓存、限流或分布式锁时引入。
- 为纯本地单进程模式保留 SQLite repository，但它必须通过同一 storage protocol，并通过相同的恢复测试。

后续满足下列任一条件时评估 Temporal、Restate 等 durable runtime：

- 有大量跨进程、跨小时/跨天任务。
- 需要 durable timers、webhook 等待、可靠消息或补偿事务。
- PostgreSQL checkpoint + 自有 worker 已经产生明显的恢复复杂度。

无论选择哪种 durable runtime，都只能位于 scheduler/worker 基础设施层，不能取代自有 AgentEvent、状态语义、幂等协议和评测轨迹。个人项目不应首日引入重型分布式编排。

### 4.6 开放协议

- MCP：首版实现 client，负责接工具和资源；对每台 server 做 allowlist、权限、超时和结果大小限制。
- Agent Skills：首版支持读取和安装，后续支持自动生成但需要审批与测试。
- A2A：只保留 task、message、artifact 的映射层。等真的需要连接远程独立 Agent 时再实现 server/client。
- OpenTelemetry：从一开始使用，避免观测数据被某个框架或 SaaS 锁住。

MCP 解决“Agent 如何调用工具/资源”，A2A 解决“独立 Agent 如何以任务方式协作”，Skills 解决“过程知识如何打包和渐进加载”，三者不能互相替代。

### 4.7 模块化与依赖治理

首版采用模块化单体，不为了“低耦合”过早拆微服务。进程部署可以集中，但代码所有权、状态边界和依赖方向必须清晰；未来只有在独立扩缩容、故障隔离或团队所有权出现真实需求时，才把某个模块拆成独立服务。

核心模块及其内聚职责：

| 模块 | 只负责 | 不负责 |
|---|---|---|
| `domain` | 稳定 ID、事件信封、任务/运行状态和值对象 | provider、数据库、HTTP、框架类型 |
| `runtime` | Agent loop、状态转换、停止与恢复协调 | 厂商 API、SQL、具体工具实现 |
| `models` | 通用模型请求/响应、能力协商、路由 | 上下文选择、工具副作用 |
| `context` | 上下文选择、预算、透明压缩 | 长期记忆持久化、模型路由 |
| `memory` | working/episodic/semantic/procedural 记忆规则 | 直接控制 Agent loop |
| `tools` | 工具协议、注册、执行生命周期、幂等 | 业务授权策略和沙箱实现细节 |
| `policy` | 权限、风险、审批与确定性决策 | 实际执行工具 |
| `scheduler` | task/subtask、lease、并发和后台恢复 | Agent 语义和工具业务逻辑 |
| `storage` | repository protocol 与数据库 adapter | 领域决策和跨模块编排 |
| `observability` | trace、metrics、redaction 和审计导出 | 成为运行状态的唯一来源 |

依赖必须单向指向抽象：

```text
apps / composition root
        ↓
application orchestration
        ↓
runtime ──→ domain + module protocols
  ↑                 ↑
adapters        stable contracts
(providers / storage / sandbox / MCP)
```

强制规则：

- 每个模块只公开 `protocol.py`、公共 DTO/event 和少量 facade；其他实现视为私有，禁止跨模块深层 import。
- `domain` 不依赖任何基础设施；`runtime` 只依赖 Protocol，不能导入 OpenAI/Anthropic SDK、SQLAlchemy model、FastAPI request 或具体 sandbox。
- provider、storage、MCP、sandbox 都是外向 adapter，通过依赖注入在 composition root 组装；核心模块不使用全局单例或 service locator。
- 跨模块同步查询使用窄 Protocol；生命周期变化和一对多通知使用版本化 AgentEvent。不要为了“事件驱动”把简单函数调用全部改成消息队列。
- 禁止建立无边界的 `common`、`utils` 或共享大模型对象；真正稳定的原语才能进入 `domain`，模块专属类型留在模块内部。
- 事件、checkpoint、tool schema 和 API DTO 都带 `schema_version`；升级采用向后兼容读取、显式迁移和有限时间双写/双读，而不是原地破坏历史数据。
- 每个 adapter 必须通过同一 contract test suite。例如 PostgreSQL/SQLite repository、OpenAI/Anthropic provider、local/container sandbox 分别验证相同协议。
- 模块升级先跑 unit + contract + replay + paired eval；高风险替换使用 feature flag、shadow run 或 canary，并保留一键回滚。

模块可替换性的验收标准：

1. 替换 OpenAI provider 为其他 provider，不修改 `runtime`、`context` 和历史事件 schema。
2. 替换 PostgreSQL repository 为 SQLite 测试实现，不修改领域和恢复逻辑。
3. 替换透明 compactor 的模型或算法，不丢失原始事件，并能重新生成压缩状态。
4. 替换本地 sandbox 为容器/远程 sandbox，不改变工具生命周期和审批协议。
5. 升级任一模块后，旧 checkpoint 与旧 AgentEvent 仍可读取、迁移或明确拒绝并给出可恢复路径。

## 5. 具体技术栈

| 层 | 推荐 | 备注 |
|---|---|---|
| 语言 | Python 3.12+（推荐 3.13） | 核心 Runtime、服务、worker 和 eval 统一使用 Python |
| 项目/依赖管理 | `uv` + `pyproject.toml` | 锁定依赖，支持 workspace/package 边界 |
| 架构 | 模块化单体 + Ports/Adapters + composition root | 模块可独立替换，不首日拆微服务 |
| Agent Runtime | 自研 | loop、状态、上下文、记忆、工具、权限、恢复均自有 |
| 异步运行时 | `asyncio` + AnyIO | 使用 TaskGroup、timeout、cancel scope 和结构化并发 |
| Model layer | 自有 `ModelProvider` + 厂商官方 SDK adapter | OpenAI、Anthropic、Google、OpenRouter、本地 compatible |
| Schema | Pydantic v2 strict + JSON Schema | 事件、状态、工具、provider、API 边界统一校验 |
| API | FastAPI + Uvicorn + SSE/WebSocket | 只做边界层，不进入 Runtime 核心 |
| HTTP client | HTTPX | provider、MCP 和普通 HTTP 工具 |
| Primary DB | PostgreSQL | 事件、投影、会话、记忆、审批和 eval |
| ORM/migrations | SQLAlchemy 2 + Alembic | repository 隔离 ORM，迁移显式可审查 |
| Optional local DB | SQLite | 单机实验 backend；保持相同 storage protocol |
| Cache/lock | Redis（按需） | 未出现真实缓存、限流、锁需求前不引入 |
| Artifacts | 本地内容寻址目录，后续 S3-compatible | 数据库只存元数据、哈希和引用 |
| Sandbox | 独立进程/容器/远程 backend | 不在 API 进程执行不可信或重计算任务 |
| Durable runtime | MVP 自有 checkpoint + worker | 后续按真实需求评估 Temporal/Restate |
| Telemetry | OpenTelemetry + append-only AgentEvent | 默认脱敏，prompt/tool content opt-in |
| Eval | pytest + pytest-asyncio + Hypothesis + 自有 runner | 结果、trajectory、恢复、成本和延迟 |
| Code quality | Ruff + Pyright strict | 核心状态禁止任意 `dict[str, Any]` 扩散 |
| Web UI | TypeScript + React + Vite | 通过版本化事件和 JSON Schema 与 Python 后端通信 |
| Desktop | Tauri（后期） | 桌面只是壳，不承载 Agent 核心状态 |

### 建议目录

```text
src/my_agent/
  domain/              # Pydantic 事件、状态、任务、权限和 artifact；零框架依赖
  application/         # 跨模块用例编排；不包含基础设施实现
  composition/         # 唯一依赖组装入口和生命周期管理
  runtime/
    protocol.py
    loop.py             # 自研 Agent loop
    state.py            # 状态投影
    events.py           # append-only AgentEvent
    reducer.py          # event -> state
    stopping.py         # 完成、预算、无进展和失败停止规则
  models/
    protocol.py         # ModelProvider / ModelRequest / ModelResponse
    gateway.py          # 路由、fallback、capability、成本与健康
    providers/
      openai.py
      anthropic.py
      google.py
      openrouter.py
      compatible.py
  context/
    protocol.py
    builder.py
    selector.py
    compactor.py        # 透明结构化压缩
    token_budget.py
  memory/
    protocol.py
    working.py
    episodic.py
    semantic.py
    procedural.py
    retrieval.py
  tools/
    protocol.py
    registry.py
    executor.py
    approval.py
    idempotency.py
  policy/
    protocol.py
  scheduler/
    protocol.py
  sandbox/
    protocol.py
  storage/
    protocol.py
    postgres/
    sqlite/
  observability/
    protocol.py
  evals/
apps/
  api/                 # FastAPI 边界；bootstrap 调用 composition root
  worker/              # 后台任务、工具和 scheduler worker
  cli/                 # Python CLI
  web/                 # React + Vite
  desktop/             # 可选 Tauri shell
baselines/
  openai_agents/       # 主要对照组，不得被核心包导入
  langgraph/           # 仅在需要时做专项对照
tests/
  unit/
  architecture/        # 禁止反向依赖和跨模块私有 import
  contract/            # provider/repository/sandbox 等 adapter 契约
  integration/
  replay/
  evals/
skills/
docs/
```

`src/my_agent/domain`、`runtime`、`context` 和 `memory` 不得依赖任何 Agent 框架。可以使用 Pydantic、数据库驱动和基础设施库，但不能导入 OpenAI Agents SDK、LangGraph、PydanticAI 等运行时类型。

## 6. 分阶段路线

### Phase 0：两周技术验证

目标不是做漂亮聊天界面，而是减少不可逆选型风险。

做 7 个 spike：

1. 实现最小 Python 自研 loop：模型调用 → tool proposal → policy → execute → result 回填 → 继续/停止，全程写入 AgentEvent。
2. 建立 OpenAI Agents SDK 对照组；用相同模型、prompt、工具、环境和预算跑相同任务，验证成对评测链路。
3. 通过自有 `ModelProvider` 接入至少 3 个模型供应商，验证工具调用、流式事件、reasoning、取消、错误和能力差异不会泄漏到核心状态。
4. 构造暂停审批 → 关闭进程 → 从 PostgreSQL 恢复 → 不重复副作用的流程，并加入 replay test。
5. 独立沙箱完成文件编辑、命令执行、网络 allowlist、资源限制、取消和产物导出。
6. 完成三组无核心改动替换测试：OpenAI ↔ 第二 provider、PostgreSQL ↔ SQLite repository、local ↔ container sandbox；同时增加架构依赖检查和 adapter contract tests。
7. 用 30 个真实任务组成首个 eval suite，记录成功率、最终状态、工具参数正确率、循环次数、上下文保持、恢复、P50/P95 延迟、token、成本和人工介入次数。

退出标准：自研 Runtime 能完成最小闭环、完整回放和恢复；对照组可以在同一评测协议中运行；模型、repository 和 sandbox 都能在不修改核心事件与状态语义的情况下替换；架构依赖和全部 adapter contract tests 通过。

### Phase 1：可每天使用的单 Agent

- 流式对话、停止、重试、steering。
- 文件、shell、web、浏览器和 MCP 工具。
- 风险分级、审批、审计和沙箱。
- PostgreSQL 事件、状态投影、会话搜索和 artifact 管理；可选 SQLite 本地 backend。
- 模型切换、失败回退、预算和成本展示。
- CLI + Web，桌面只做薄壳。
- 每次提交跑回归 eval。

### Phase 2：真正的个人化

- 结构化用户偏好与项目事实。
- 记忆建议、diff、审批、纠错和遗忘。
- Agent Skills 安装、渐进加载、版本和安全扫描。
- 从成功/失败 trajectory 生成“技能改进建议”，不直接静默改写。
- 日程、消息、邮件、云盘等个人连接器。

### Phase 3：长任务和主动性

- 定时任务、事件触发、webhook、后台通知。
- 用真实恢复复杂度评估是否引入 Temporal、Restate 或其他 durable runtime。
- 任务暂停/恢复、lease、重试、补偿和幂等。
- 子任务并行、上下文隔离、权限衰减和结果汇总。
- A2A interoperability（只有出现真实远程 Agent 需求时）。

### Phase 4：自我改进闭环

- 生产失败自动进入候选 eval，而不是直接修改 prompt。
- prompt、tool description、model routing、skill 的每次变更都先跑离线 eval。
- shadow run/A-B test 后再推广。
- 技能修改必须通过静态检查、沙箱测试、回归 eval 和用户审批。
- 保留一键回滚与完整 provenance。

## 7. 评测体系

评测对象必须是“模型 + harness + 工具 + 环境”的整体，不只是最终文本。

OpenAI Agents SDK 对照组和自研 Runtime 必须按任务成对运行。配对任务固定模型、reasoning 配置、prompt、工具、初始环境、预算和成功条件；报告同时分离执行过程、最终交付、结果正确性、证据、平台特性影响和可复现性，避免把模型差异误判为 Runtime 改进。

每个任务保存：

- 稳定 task ID、场景、来源、创建时间和两侧 Agent/runtime 身份。
- 输入与初始环境快照。
- 成功条件和允许的副作用。
- 两侧所有尝试的完整 transcript/trajectory、工具事件、错误和最终答案。
- 最终环境状态和 artifacts。
- 模型、prompt、skill、tool、runtime 的版本。
- token、成本、延迟、重试、取消、恢复和人工介入。
- 数据缺失、平台展示、抓取时间和证据来源。

配对与裁决规则：

- `cross_agent`：输入等价且两侧是不同 Runtime，才可用于对照结论。
- `self_comparison`：同一 Runtime 的重复执行，只用于稳定性与可复现性。
- `excluded`：输入、附件、业务对象或证据不等价，不进入胜负聚合。
- 区分同输入 retry 与 changed input；新增日志、链接、约束或问题后必须建立新任务版本。
- 每侧保留全部尝试，并按预先定义的规则选择一个 canonical execution；不能看到结果后再挑最好的一次。

逐案按因果顺序评价：任务理解与路由 → 执行与恢复 → 最终答案形成 → 格式/平台交付 → 业务正确性与证据。交付状态单独标记 `completed`、`process_only`、`execution_error`、`upstream_unavailable` 或 `empty`；为主要差异记录主根因、证据、置信度和未解决疑点，避免把一个执行故障在多个指标中重复扣分。

grader 优先级：

1. 确定性结果检查：数据库状态、文件 diff、测试、schema、是否真正发送/创建。
2. trajectory 检查：是否调用禁用工具、是否越权、步骤是否冗余、是否泄漏秘密。
3. LLM judge：仅用于语气、完整性、设计质量等难以程序化的指标，并用人工标注集校准。
4. 人工评测：高风险和主观体验抽样。

至少分两套：

- Capability eval：当前还做不好的困难任务，用于爬坡。
- Regression eval：已经能稳定完成的任务，目标接近 100%，用于防退化。

首批任务建议覆盖：信息检索、文件处理、编码修复、浏览器操作、个人助理、长任务恢复、提示注入、错误工具、审批拒绝、用户中途纠偏和记忆冲突。

## 8. 当前不建议做的事情

- 不要让 OpenAI Agents SDK、LangGraph、PydanticAI 或其他框架成为核心 Runtime 的事实来源。
- 不要把厂商的 `previous_response_id`、conversation 或 opaque compaction 当作唯一状态存储。
- 不要为了“全自研”重写 HTTP、数据库、类型校验和可观测性等成熟基础设施；全自研指 Agent 行为语义自主掌握。
- 不要建立万能 `common`、`utils`、`services` 包或让模块互相读取内部实现；共享应来自稳定契约，而不是方便导入。
- 不要为了模块化过早拆微服务；部署边界应由扩缩容、故障隔离和所有权需求驱动。
- 不要第一天就搭复杂多 Agent 组织结构。
- 不要把所有流程都画成 LangGraph。
- 不要让 LangChain message/tool 类型进入数据库 schema。
- 不要把向量数据库等同于记忆系统。
- 不要让 Agent 静默改写自身 prompt、skills 或代码。
- 不要把批准过一次的 shell 工具视为之后所有命令都安全。
- 不要用一个万能工具暴露整台机器和全部凭据。
- 不要在没有 eval 的情况下凭体感频繁更换模型和 prompt。
- 不要首版同时做 Web、桌面、移动端、十种消息渠道；先让 Runtime + API/worker + CLI/Web 的能力闭环成立。

## 9. 已确认的产品基线

以下决定已确认，作为 Phase 0 和 Phase 1 的默认产品约束：

1. 核心场景：首版聚焦“研究检索 + 本地文件处理 + 编码任务”，先把可验证的完整闭环做深，不同时扩展个人事务和大量消息渠道。
2. 部署与数据：采用 local-first。Runtime、事件、记忆、trace 和文件默认保存在本机；未来可增加同步和远程 worker，但不能改变本地数据主权。
3. LLM：允许使用成熟云端 LLM，也支持仅本地模型模式。所有模型都通过自有 `ModelProvider` 接入；凭据永不进入模型上下文，敏感内容按策略脱敏。
4. 首批平台：优先支持 Windows，内部工具、路径、进程和沙箱协议保持跨平台，后续扩展 Linux/macOS。
5. 自主权限：工作区读取、受限文件修改、普通命令和测试可自动执行，并保留 diff、事件和撤销依据；访问工作区外资源、安装软件、外部通信、提交代码、删除、支付、生产发布和权限变更按风险请求审批。
6. 记忆：当前任务历史和工具结果自动保存；项目事实带来源写入或提议；用户长期偏好确认后写入；敏感信息默认不进入长期记忆；所有记忆可查看、纠正、删除和导出。

商业/开源策略、多设备云同步、移动端、A2A 和大规模主动任务暂不阻塞 Phase 0，等核心 Runtime 和首个产品闭环通过评测后再决定。

## 10. 最终选型建议

### 默认方案（推荐）

Python 3.12+（推荐 3.13）+ 自研 Agent Runtime + 自有领域事件 + 自有 `ModelProvider` + Pydantic v2 + asyncio/AnyIO + FastAPI + PostgreSQL + SQLAlchemy/Alembic + MCP + Agent Skills + 独立沙箱 + OpenTelemetry。

成熟 LLM 和厂商官方 API SDK 可以直接使用，但必须位于 provider adapter；OpenAI Agents SDK 只作为独立对照组。这个方案优先保证 Agent 自主性、可控性、可回放性、跨模型迁移和长期产品价值。

### 本地轻量模式

保持同一 Python Runtime 和领域协议，把 PostgreSQL repository 替换为 SQLite repository，artifact 保存在本地内容寻址目录。该模式用于单机实验和快速分发，不能形成另一套状态语义。

### 最快可用方案

直接 fork Hermes 或使用 OpenAI Agents SDK/PydanticAI 搭建成品。适合验证具体产品场景，不符合“除 LLM 外核心 Agent 全自研”的长期目标，因此只作为原型或对照路线。

## 11. 官方资料

- [LangChain Agents](https://docs.langchain.com/oss/python/langchain/agents)
- [LangGraph 概览](https://langchain-ai.github.io/langgraph/index.html)
- [LangGraph persistence / memory](https://langchain-ai.github.io/langgraph/concepts/time-travel/)
- [Pi Agent Harness](https://github.com/earendil-works/pi)
- [Pi Agent Core 文档](https://github.com/badlogic/pi-mono/blob/main/packages/agent/README.md)
- [Hermes Agent](https://github.com/NousResearch/hermes-agent)
- [Hermes 架构](https://hermes-agent.nousresearch.com/docs/developer-guide/architecture)
- [Hermes memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory/)
- [OpenAI Agents SDK Python](https://openai.github.io/openai-agents-python/)
- [OpenAI Agents SDK Python human-in-the-loop](https://openai.github.io/openai-agents-python/human_in_the_loop/)
- [PydanticAI durable execution](https://pydantic.dev/docs/ai/capabilities/durable_execution/overview/)
- [Python asyncio](https://docs.python.org/3/library/asyncio.html)
- [uv](https://docs.astral.sh/uv/)
- [Pydantic](https://docs.pydantic.dev/latest/)
- [FastAPI](https://fastapi.tiangolo.com/)
- [SQLAlchemy 2](https://docs.sqlalchemy.org/en/20/)
- [PostgreSQL](https://www.postgresql.org/docs/)
- [MCP specification](https://modelcontextprotocol.io/specification/)
- [A2A core concepts](https://a2a-protocol.org/latest/topics/key-concepts/)
- [Agent Skills specification](https://agentskills.io/specification)
- [Restate durable agents](https://docs.restate.dev/ai/patterns/durable-agents)
- [OpenTelemetry GenAI observability](https://opentelemetry.io/blog/2026/genai-observability/)
- [Anthropic: Building effective agents](https://www.anthropic.com/engineering/building-effective-agents)
- [Anthropic: Demystifying evals for AI agents](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)
- [Anthropic: How we contain Claude across products](https://www.anthropic.com/engineering/how-we-contain-claude)
- [OpenAI: A practical guide to building agents](https://openai.com/business/guides-and-resources/a-practical-guide-to-building-ai-agents/)

## 12. 下一步

下一步进入 Phase 0，不再评选核心 Agent 框架：

1. 建立模块目录、公开 Protocol、composition root 和架构依赖测试，先锁定允许的依赖方向。
2. 用 Pydantic 定义 `AgentEvent`、`AgentState`、`ModelRequest/Response`、`ToolSpec`、`ApprovalRequest` 和 `RunCheckpoint`。
3. 实现 append-only event store、state reducer 和最小异步 Agent loop。
4. 实现 OpenAI `ModelProvider` adapter，但不使用 OpenAI Agents SDK Runtime，并为 provider 建立 contract test。
5. 在 `baselines/openai_agents/` 建立可运行的对照组。
6. 完成 provider、repository、sandbox 和 compactor 的最小替换测试。
7. 先写 10 个最小确定性任务，再扩展到 30 个真实任务；所有新能力必须同时进入 replay 和 paired eval。

两周后的决策重点不再是“选哪个 Runtime”，而是用数据确认自研 loop 的事件语义、provider 边界、上下文策略、恢复协议和首个产品闭环。
