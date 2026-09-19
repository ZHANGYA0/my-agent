# 从会话到输出：核心原理与主链路

本文用于在阅读源码前建立全局认识，只介绍：

- 系统当前的整体结构；
- 一条用户消息生成输出的核心链路；
- 理解主链路必需的实体类。

实现细节、异常处理和扩展能力请直接阅读对应源码。

## 1. 核心心智模型

一句话概括：

> `AgentLoop` 通过“调用模型 → 执行工具 → 再调用模型”的循环推进任务；过程中发生的一切都记录为 `AgentEvent`，当前状态和最终输出再由事件重放得到。

系统中的业务层级是：

```text
Conversation（一段连续会话）
└─ Run（处理一条用户消息的一次执行）
   └─ Turn（Run 内的一次模型调用）
      └─ 过程中产生一系列 AgentEvent
```

- 一个 Conversation 包含多个前后相连的 Run。
- 用户首次提问或继续追问，都会创建一个新 Run。
- 简单回答通常只有一个 Turn。
- 如果模型需要工具，一个 Run 会经历多个 Turn。

## 2. 当前实现原理图

```mermaid
flowchart LR
    User["用户 / 调用方"]
    Entry["API / CLI"]
    Components["ApplicationComponents<br/>共享对象图"]
    Service["AgentService<br/>适配事件流与最终视图"]

    subgraph Runtime["核心运行时"]
        Loop["AgentLoop<br/>状态机与主循环"]
        Reducer["Reducer<br/>事件重放为状态"]
        Context["DefaultContextBuilder<br/>组装 ModelRequest"]
        Tool["DefaultPolicyEngine + DefaultToolExecutor<br/>授权与工具执行"]
    end

    subgraph Models["模型调用"]
        Router["RoutedModelProvider<br/>选择模型路线"]
        Gateway["ModelGateway<br/>限流、超时与重试"]
        Provider["ModelProvider Adapter<br/>适配厂商协议"]
    end

    subgraph Storage["持久化"]
        Projecting["ProjectingEventStore"]
        Events["EventStore<br/>事实源"]
        Projection["ProjectionStore<br/>查询加速"]
    end

    Components --> Service
    Components --> Loop
    Components --> Projecting
    User --> Entry --> Service --> Loop
    Loop <-->|"事件重放 / 当前状态"| Reducer
    Loop --> Context --> Router --> Gateway --> Provider --> Loop
    Loop --> Tool --> Loop
    Loop -->|"append / load"| Projecting
    Service -->|"load"| Projecting
    Projecting ==>|"1. 先保存或读取事实"| Events
    Projecting ==>|"2. 再应用或重建投影"| Projection
    Projecting -->|"返回 AgentEvent"| Loop
    Projecting -->|"返回 AgentEvent"| Service
    Service -->|"重建最终视图"| Reducer
    Service --> Entry --> User
```

各部分的边界：

- `API / CLI`：接收请求、返回结果。
- `ApplicationComponents`：组合根创建的共享对象图，保存 Service、Runtime、存储和观测组件的入口。
- `AgentService`：消费 Runtime 的事件流，并返回重建后的视图。
- `AgentLoop`：决定下一步调用模型、执行工具、等待审批或结束。
- `DefaultContextBuilder`：把已选择的历史、本轮内容和工具说明组装为 `ModelRequest`。
- `RoutedModelProvider / ModelGateway / ModelProvider`：依次负责选路、调用可靠性和厂商协议适配。
- `ProjectingEventStore`：Runtime 使用的持久化门面；把事实读写委托给 `EventStore`，并在事实写入成功后协调 `ProjectionStore`。
- `EventStore`：保存不可变事实，是恢复与重建状态的依据。
- `Reducer`：把事件解释成当前状态。
- `ProjectionStore`：服务搜索和列表查询，可由事件重新生成。

## 3. 从用户消息到最终输出

```mermaid
flowchart TD
    Input["1. 用户发送消息"]
    Start["2. 创建 Run<br/>写入 run.started"]
    State["3. Reducer 重建 RunState"]
    Context["4. 选择历史并构建 ModelRequest"]
    Guard{"5. 预算与能力允许？"}
    Model["6. 调用模型"]
    Result{"7. ModelResponse"}
    Tool["8A. 授权并执行工具<br/>写入工具结果"]
    Complete["8B. 写入最终消息<br/>完成 Run"]
    View["9. 加载事件并重建 RunView"]
    Output["10. 返回最终输出"]
    Stop["记录失败或预算耗尽"]

    Input --> Start --> State --> Context --> Guard
    Guard -- 否 --> Stop --> View
    Guard -- 是 --> Model --> Result
    Result -- tool_calls --> Tool --> State
    Result -- final_text --> Complete --> View --> Output
```

核心过程只有以下几步：

1. `AgentLoop.start()` 创建首个 Run；`follow_up()` 在已有 Conversation 中创建后续 Run。
2. Runtime 先写入 `run.started`，保存本次执行的起点。
3. `reduce_run(events)` 得到 `RunState`，Runtime 据此判断下一步。
4. 后续 Run 由 `AgentLoop` 选择 Conversation 历史；`DefaultContextBuilder` 将历史与当前 Run 内容组装为 `ModelRequest`。
5. 模型返回 `final_text` 时结束 Run；返回 `tool_calls` 时执行工具，再进入下一轮模型调用。
6. 事件流结束后，`AgentService` 重新加载事件并构造 `RunView`，将最终输出交给调用方。

典型的模型主干事件是：

```text
run.started
→ context.window_selected
→ turn.started
→ model.started
→ message.delta*
→ model.completed
→ message.completed
→ turn.completed
→ run.completed
```

存在工具时，中间会插入：

```text
tool.proposed
→ 授权或人工审批
→ tool.started
→ tool.completed / tool.failed
→ 下一次 Turn
```

## 4. 必须认识的核心类型

### `AgentEvent`

位置：`src/my_agent/domain/events.py`

不可变的事实记录。`run_id` 和 `conversation_id` 表示归属，`sequence` 表示 Run 内顺序，`type` 和 `payload` 描述发生的事情。

### `RunState`

位置：`src/my_agent/domain/models.py`

单个 Run 的事件重放结果，包含当前状态、上下文项、待处理工具、用量、输出和错误。`AgentLoop` 根据它决定下一步。它不是独立保存的事实。

### `ModelInputItem`

位置：`src/my_agent/domain/models.py`

模型上下文中的统一数据结构，表示：

```text
message | tool_call | tool_result
```

它既用于 `RunState.items` 保存当前 Run 的模型输入历史，也用于 `ModelRequest.items` 表示本次实际发送给 Provider 的输入。

### `ToolCall`

位置：`src/my_agent/domain/models.py`

模型提出的一次结构化工具调用，包含调用 ID、工具名和参数。

### `ModelProviderCapabilities` / `ModelRoutingDecision`

位置：`src/my_agent/domain/models.py`

- `ModelProviderCapabilities`：描述当前 Provider Adapter 实际支持的流式输出、工具调用、推理强度和 Prompt Cache 能力；
- `ModelRoutingDecision`：记录 Router 本次选择或降级到了哪条 `ModelRoute`。

### `ModelRequest` / `ModelResponse`

位置：`src/my_agent/domain/models.py`

Provider 无关的模型输入和输出：

- `ModelRequest`：指令、上下文、工具说明和输出限制；
- `ModelResponse`：最终文本、工具调用、Token 用量和 Provider 元数据。路由结果由 `ModelRoutingDecision` 单独表达。

### `ConversationToolGrant`

位置：`src/my_agent/domain/models.py`

从授权事件重建出的会话级工具权限。它只描述此前已经授予的最小权限，不代表一次新的工具调用已经通过授权。

### `RunBudget`

位置：`src/my_agent/domain/models.py`

限制 Run 的最大 Turn、Token、时间、费用和重复工具调用次数。

### `ConversationRunProjection` / `ConversationProjection`

位置：`src/my_agent/domain/models.py`

- `ConversationRunProjection`：单个 Run 在会话中的精简投影，保留关系、状态、模型和最终结果；
- `ConversationProjection`：由整个 Conversation 的事件重建出的当前会话视图。

`ConversationProjection` 的核心内容是：

```text
runs: list[ConversationRunProjection]
messages: list[ConversationMessage]
undone_run_ids
```

### `RunView` / `ConversationView`

位置：`src/my_agent/application/service.py`

应用层的返回对象：

```text
RunView          = RunState + 原始事件
ConversationView = ConversationProjection + 原始事件
```

### `ApplicationComponents`

位置：`src/my_agent/composition/bootstrap.py`

应用启动时构造的共享组件集合。`service` 和 `runtime` 是同一对象图的不同入口，并共享同一个 `ProjectingEventStore`。

## 5. 最关键的架构原则

```mermaid
flowchart LR
    Action["Runtime 发生动作"]
    Pipeline["ProjectingEventStore<br/>协调写入"]
    Store["EventStore<br/>事实源"]
    Event["AgentEvent 列表"]
    Reducer["Reducer"]
    State["RunState / ConversationProjection<br/>当前视图"]
    Query["ProjectionStore<br/>查询视图"]

    Action --> Pipeline
    Pipeline ==>|"1. append / load_all"| Store
    Pipeline ==>|"2. apply / rebuild"| Query
    Store -->|"load"| Event --> Reducer --> State
```

需要严格区分：

```text
AgentEvent              已发生且持久化的事实
RunState                单个 Run 的执行状态
ConversationProjection  单个会话的当前视图
ProjectionStore         面向搜索和列表的数据库派生数据
```

写入时先保存 `AgentEvent`，再更新查询投影。查询投影失败不会撤销事实，并且可以从 EventStore 重建。

多轮会话也不额外保存一份可变会话对象。每个新 Run 通过 `parent_run_id` 连接前一个 Run，Reducer 再重建出完整 Conversation。

## 6. 阅读主链路的源码入口

按以下顺序阅读即可：

```text
application/service.py
  AgentService.start() / follow_up() / get()

runtime/loop.py
  AgentLoop.start() / follow_up() / _continue_unobserved()

runtime/reducer.py
  reduce_run() / reduce_conversation()

domain/events.py
  EventType / AgentEvent

domain/models.py
  RunState / ModelInputItem / ModelProviderCapabilities
  ModelRoutingDecision / ConversationToolGrant
  ConversationRunProjection / ConversationProjection
  ModelRequest / ModelResponse

context/builder.py
  DefaultContextBuilder.build()

storage/projecting_store.py
  ProjectingEventStore.append()

composition/bootstrap.py
  ApplicationComponents / build_container()
  查看所有组件如何装配并共享依赖
```

阅读 `AgentLoop._continue_unobserved()` 时，只追踪这一条主线：

```text
重建状态
→ 有未完成工具则处理工具
→ 否则构建上下文并调用模型
→ 得到工具调用则继续循环
→ 得到最终文本则结束
```

Retry、Undo、Steering、恢复、上下文压缩和可观测性都是这条主链路上的扩展分支，理解主循环后再分别阅读。
