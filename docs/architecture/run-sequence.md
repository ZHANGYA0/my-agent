# `run()` 调用时序图

本文对应当前项目的真实代码，帮助快速理解下面这次调用内部发生了什么：

```python
from my_agent.apps.cli import run

run(PROMPT, provider=None, model=None, show_events=True)
```

## 一句话理解

`cli.run()` 负责读取配置和输出结果；`AgentService` 负责一个应用用例；`AgentLoop` 负责多轮状态机；
模型只能提出答案或工具调用；所有状态变化先写入 `EventStore`，再由 `reducer` 重建当前状态。

```text
debug_agent.py
  → cli.run()
  → build_container()
  → AgentService.start()
  → AgentLoop.start()
  → AgentLoop._continue()
  → ModelProvider.generate()
  → Tool / final answer
  → EventStore
  → RunView
  → CLI 输出
```

## 完整主流程

```mermaid
sequenceDiagram
    autonumber
    actor User as 调试者
    participant Debug as debug_agent.py
    participant CLI as apps.cli.run
    participant Settings as Settings
    participant Bootstrap as build_container
    participant Service as AgentService
    participant Loop as AgentLoop
    participant Store as EventStore
    participant Reducer as reduce_events
    participant Context as ContextBuilder
    participant Provider as ModelProvider
    participant Policy as PolicyEngine
    participant Registry as ToolRegistry
    participant Executor as ToolExecutor
    participant Tool as AgentTool

    User->>Debug: 运行 Python 文件
    Debug->>CLI: run(PROMPT, None, None, True)
    CLI->>Settings: Settings()
    Settings-->>CLI: Provider、模型、密钥等配置
    CLI->>Bootstrap: build_container(settings)
    Bootstrap->>Store: 创建并 initialize()
    Bootstrap->>Provider: 创建模型 adapter
    Bootstrap->>Registry: 注册内置工具
    Bootstrap->>Loop: 注入所有端口和配置
    Bootstrap->>Service: 创建 AgentService
    Bootstrap-->>CLI: ApplicationComponents

    CLI->>Service: start(prompt, model, instructions)
    Service->>Loop: start(...) 异步事件流
    Loop->>Store: append(run.started)
    Store-->>Loop: AgentEvent #1
    Loop-->>Service: yield run.started

    loop 每一轮 Agent 状态机
        Loop->>Store: load(run_id)
        Store-->>Loop: 历史 AgentEvent[]
        Loop->>Reducer: reduce_events(events)
        Reducer-->>Loop: RunState

        alt Run 已 completed/failed/paused
            Loop-->>Service: 停止事件流
        else 存在没有 tool_result 的 ToolCall
            Loop->>Registry: get(call.name)
            Registry-->>Loop: Tool + ToolSpec
            Loop->>Policy: evaluate(spec, call, context)

            alt Policy 允许执行
                Loop->>Store: append(tool.started)
                Loop->>Executor: execute(call, context)
                Executor->>Tool: execute(arguments, context)
                Tool-->>Executor: output
                Executor-->>Loop: 序列化 output
                Loop->>Store: append(tool.completed)
                Note over Loop: 回到循环顶部，重新从事件重建状态
            else Policy 要求人工审批
                Loop->>Store: append(tool.approval_required)
                Loop->>Store: append(run.paused)
                Loop-->>Service: 停止事件流，等待 resume
            else Policy 拒绝
                Loop->>Store: append(tool.denied)
                Note over Loop: 拒绝原因作为错误 ToolResult 回填模型
            end

        else 没有待处理工具
            Loop->>Store: append(turn.started)
            Loop->>Reducer: 重新重放最新事件
            Reducer-->>Loop: 最新 RunState
            Loop->>Context: build(state, tool_specs)
            Context-->>Loop: ModelRequest
            Loop->>Store: append(model.started)
            Loop->>Provider: generate(ModelRequest)
            Provider-->>Loop: ModelResponse
            Loop->>Store: append(model.completed)

            alt 模型返回 ToolCall
                Loop->>Store: append(turn.completed: tool_calls)
                Note over Loop: 下一次循环处理 unresolved ToolCall
            else 模型返回 final_text
                Loop->>Store: append(message.completed)
                Loop->>Store: append(turn.completed: final_answer)
                Loop->>Store: append(run.completed)
                Loop-->>Service: 停止事件流
            else 模型既无文本也无工具调用
                Loop->>Store: append(run.failed)
                Loop-->>Service: 停止事件流
            end
        end
    end

    Service->>Store: load(run_id)
    Store-->>Service: 完整 AgentEvent[]
    Service->>Reducer: reduce_events(events)
    Reducer-->>Service: 最终或暂停 RunState
    Service-->>CLI: RunView(state, events)
    CLI-->>User: 输出 run_id、status、answer、events
    CLI->>Bootstrap: container.close()
    Bootstrap->>Store: close()
```

## 最常见的两轮工具调用

当模型第一次请求 `echo`，第二次根据工具结果给出答案时，主干可以简化为：

```mermaid
sequenceDiagram
    autonumber
    participant Loop as AgentLoop
    participant Store as EventStore
    participant LLM as DeepSeek/OpenAI
    participant Policy as PolicyEngine
    participant Tool as echo Tool

    Loop->>Store: run.started
    Loop->>Store: turn.started #1
    Loop->>LLM: 第一次 generate(user message + tools)
    LLM-->>Loop: ToolCall(echo, text)
    Loop->>Store: model.completed + turn.completed

    Loop->>Policy: 是否允许 echo
    Policy-->>Loop: ALLOW (R0 只读)
    Loop->>Tool: execute(text)
    Tool-->>Loop: 原样文本
    Loop->>Store: tool.completed

    Loop->>Store: turn.started #2
    Loop->>LLM: 第二次 generate(user + tool_call + tool_result)
    LLM-->>Loop: final_text
    Loop->>Store: message.completed
    Loop->>Store: turn.completed + run.completed
```

对应事件通常是：

```text
01 run.started
02 turn.started
03 model.started
04 model.completed
05 turn.completed
06 tool.proposed
07 tool.started
08 tool.completed
09 turn.started
10 model.started
11 model.completed
12 message.completed
13 turn.completed
14 run.completed
```

关键点：工具执行后不会直接完成 run。工具输出必须回填给模型，所以通常还会有第二次模型调用。

## 高风险工具暂停与恢复

`run_command` 属于 R2。默认策略不会立即执行，而是暂停等待用户决定：

```mermaid
sequenceDiagram
    autonumber
    actor User as 用户
    participant CLI as cli.run / cli.resume
    participant Service as AgentService
    participant Loop as AgentLoop
    participant Store as EventStore
    participant Policy as PolicyEngine
    participant Tool as run_command
    participant LLM as ModelProvider

    Loop->>Policy: evaluate(run_command)
    Policy-->>Loop: REQUIRE_APPROVAL
    Loop->>Store: tool.approval_required
    Loop->>Store: run.paused
    Loop-->>CLI: status=paused + run_id

    User->>CLI: resume(run_id, approve/deny)
    CLI->>Service: resume(run_id, decision)
    Service->>Loop: resume(...)
    Loop->>Store: load + reduce_events

    alt 用户批准
        Loop->>Store: tool.approved
        Loop->>Tool: execute()
        Tool-->>Loop: output
        Loop->>Store: tool.completed
    else 用户拒绝
        Loop->>Store: tool.denied
        Note over Loop: reducer 生成 is_error=true 的 ToolResult
    end

    Loop->>LLM: 带 ToolResult 继续下一轮
    LLM-->>Loop: 新 ToolCall 或 final_text
```

## 每层究竟负责什么

| 层 | 负责 | 不负责 |
|---|---|---|
| `debug_agent.py` | 提供可下断点的调用入口 | Agent 逻辑 |
| `cli.run()` | 参数、配置、输出 | 状态机决策 |
| `build_container()` | 选择并装配具体实现 | 执行 run |
| `AgentService` | 完成一个应用用例，返回 `RunView` | 模型或工具决策 |
| `AgentLoop` | 多轮推进、停止、暂停、恢复 | 厂商格式、SQL、工具业务 |
| `ContextBuilder` | 从状态构造统一模型请求 | 调模型 |
| `ModelProvider` | 厂商格式转换和 API 调用 | 决定工具是否获准 |
| `PolicyEngine` | 允许、拒绝、要求审批 | 执行工具 |
| `ToolExecutor` | 调用工具并统一输出或错误 | 风险决策 |
| `EventStore` | 按序追加和读取事实 | 解释状态含义 |
| `reduce_events()` | 从事件确定性计算状态 | 产生副作用 |

## 建议断点顺序

第一次调试时按顺序设置：

1. `apps/cli.py::run()`：确认配置和调用参数。
2. `application/service.py::AgentService.start()`：确认应用用例边界。
3. `runtime/loop.py::AgentLoop.start()`：观察 `run.started`。
4. `runtime/loop.py::AgentLoop._continue()`：观察每轮状态。
5. `models/providers/openai.py::generate()`：观察 DeepSeek/OpenAI 请求响应。
6. `runtime/loop.py::AgentLoop._handle_call()`：观察工具和权限分支。
7. `runtime/reducer.py::reduce_events()`：观察事件如何恢复 `RunState`。

配合下面的入口运行：

```powershell
python scripts/debug_agent.py
```
