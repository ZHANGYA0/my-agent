# Agent 状态管理：从概念到源码

这是一章面向状态管理初学者的说明。读完后，你应该能够回答：

- Agent 为什么需要状态？
- `AgentEvent` 和 `RunState` 有什么区别？
- 事件、状态、动作和命令如何关联？
- `Reducer` 与 `AgentLoop` 分别负责什么？
- 工具调用、人工审批和崩溃恢复如何通过状态实现？
- 哪些状态是非法的？
- 事件越来越多后如何优化？

如果只记一句话，请记住：

> Event 记录已经发生的事实，State 表示这些事实累积后的现在，AgentLoop 根据现在决定下一步。

## 1. Agent 为什么需要状态

普通的一次性 LLM 调用可以非常简单：

```text
用户输入 → 模型 → 最终文本
```

但 Agent 可能需要：

```text
用户输入
→ 模型提出工具调用
→ 权限判断
→ 等待用户批准
→ 执行工具
→ 把结果交还模型
→ 模型继续调用工具
→ 最终回答
```

系统必须随时知道：

- 当前任务是否还在运行；
- 已经调用模型多少轮；
- 模型提出了哪些工具调用；
- 哪些工具已经执行，哪些仍在等待；
- 是否正在等待人工批准；
- 工具结果是否已经回填给模型；
- 是否已有最终答案；
- 失败发生在哪一步；
- 进程重启后应该从哪里继续。

这些信息合起来就是运行状态。

没有明确状态时，控制逻辑通常会散落在大量布尔变量中：

```python
is_running = True
is_waiting = False
tool_finished = False
has_answer = False
```

这种实现很容易产生矛盾：

```text
is_running = False
is_waiting = False
tool_finished = False
has_answer = False
```

此时任务究竟是暂停、失败，还是程序忘记更新变量？很难判断。

本项目使用明确的 `RunStatus` 和事件历史消除这种歧义。

## 2. 四个必须分清的概念

### 2.1 Event：已经发生的事实

事件使用过去式语义：

```text
run.started
model.completed
tool.proposed
tool.approved
tool.completed
run.failed
```

事件一旦写入就不修改。它回答：

> 过去发生过什么？

例如：

```python
AgentEvent(
    run_id="...",
    sequence=8,
    type="tool.completed",
    payload={
        "call": {"call_id": "call-1", "name": "echo"},
        "output": "hello",
    },
)
```

它只表达工具已经完成，不负责决定下一步。

### 2.2 State：当前状态

`RunState` 回答：

> 根据目前全部事实，任务现在是什么情况？

例如：

```python
RunState(
    status="paused",
    turns=2,
    pending_tool_call=ToolCall(name="run_command", ...),
    output=None,
)
```

状态可以变化，但它不是独立事实源。当前状态由事件重放得出。

### 2.3 Command：请求系统做某件事

Command 表达意图，不保证成功：

```text
StartRun
ApproveTool
ExecuteTool
CallModel
```

例如用户提交 `ApproveTool`，系统可能发现任务已经超时或工具调用不存在，因此命令失败。

事件和命令不能混淆：

```text
ApproveTool     请求批准
tool.approved   批准已经成立
```

当前项目还没有为所有 Command 建立独立 Python 类，但 `start()`、`resume()` 和内部方法承担了命令入口的职责。

### 2.4 Action：Runtime 决定执行的下一步

Action 是状态机根据当前状态选出的行为：

```text
停止
调用模型
检查工具权限
执行工具
暂停等待审批
写入失败事件
```

当前项目的 Action 主要体现在 `AgentLoop` 的分支和方法调用中，还没有单独定义 `Action` 类型。

## 3. 四者的完整关系

```text
外部 Command
      ↓
AgentLoop 读取 RunState
      ↓
选择 Action
      ↓
调用模型 / 工具 / Policy
      ↓
写入新的 AgentEvent
      ↓
Reducer 应用 AgentEvent
      ↓
得到新的 RunState
```

数学上可以简化为：

```text
State(t) = reduce(Event[1...t])
```

然后：

```text
Action(t+1) = decide(State(t), 外部结果)
```

执行 Action 后产生下一批事件：

```text
Event(t+1...) = execute(Action(t+1))
```

这构成闭环：

```text
Event → State → Action → Event → State → Action
```

## 4. RunState 包含什么

当前 `RunState` 定义在 `src/my_agent/domain/models.py`：

| 字段 | 含义 | 谁使用 |
|---|---|---|
| `run_id` | 一次任务的唯一标识 | 所有模块 |
| `conversation_id` | 多个顺序 Run 共享的会话标识 | Runtime、API、Trace |
| `parent_run_id` | Follow-up 所指向的前一个 Run | 会话投影、并发保护 |
| `status` | new/running/paused/completed/failed | AgentLoop、API、前端 |
| `model` | 当前模型名 | ContextBuilder、Provider |
| `instructions` | 系统指令 | ContextBuilder、Provider |
| `items` | 归一化对话、工具调用和工具结果 | ContextBuilder、Provider |
| `pending_tool_call` | 等待用户决定的工具调用 | AgentLoop、审批 UI |
| `output` | 最终答案 | API、CLI、前端 |
| `error` | 最终失败原因 | API、CLI、监控 |
| `turns` | 已完成的模型轮数 | 最大轮数规则、评测 |
| `last_sequence` | 已应用到哪条事件 | 并发和调试 |

### State 不等于 LLM 上下文

模型上下文只是 `RunState.items`：

```text
RunState
├─ status                  Runtime 控制信息
├─ turns                   Runtime 控制信息
├─ pending_tool_call       审批信息
├─ error                   运行结果
└─ items                   LLM 上下文
```

不应该把所有 Runtime 内部状态都塞进 Prompt。模型不需要知道数据库事件序号，也不能通过 Prompt 修改审批状态。

## 5. Run 的生命周期

当前顶层状态图如下：

```text
                       run.started
        ┌─────┐  ─────────────────────▶  ┌─────────┐
        │ NEW │                          │ RUNNING │
        └─────┘                          └────┬────┘
                                                │
                     approval required          │ final answer
                              │                 │
                              ▼                 ▼
                         ┌────────┐       ┌───────────┐
                         │ PAUSED │       │ COMPLETED │
                         └───┬────┘       └───────────┘
                             │ approve / deny
                             └──────────────▶ RUNNING

        NEW / RUNNING / PAUSED
                     │ unrecoverable error
                     ▼
                ┌────────┐
                │ FAILED │
                └────────┘
```

`COMPLETED` 和 `FAILED` 是 Run 终态。终态 Run 不应继续调用模型或工具；后续用户消息会在同一
Conversation 中创建带 `parent_run_id` 的新 Run，而不是重新打开终态。

`PAUSED` 不是终态，它表示 Runtime 有意停止执行，等待一个外部 Command。

## 6. 两类状态转换规则

“状态转换规则”在当前项目里分成两类，不能混为一谈。

### 6.1 Event → State：Reducer 规则

形式：

```text
旧 RunState + AgentEvent → 新 RunState
```

位置：`src/my_agent/runtime/reducer.py`

主要规则：

| Event | RunState 变化 |
|---|---|
| `run.started` | status=running，保存模型、指令和用户输入 |
| `turn.started` | turns + 1 |
| `model.completed` | 把 ToolCall 加入 items |
| `message.completed` | 把 assistant message 加入 items，设置 output |
| `tool.approval_required` | 设置 pending_tool_call |
| `tool.approved` | 清空 pending_tool_call，status=running |
| `tool.denied` | 清空 pending，加入错误 ToolResult，status=running |
| `tool.completed` | 加入成功 ToolResult |
| `tool.failed` | 加入失败 ToolResult |
| `run.paused` | status=paused |
| `run.completed` | status=completed |
| `run.failed` | status=failed，设置 error |

Reducer 不调用模型、不执行工具、不访问数据库。相同事件序列必须得到相同状态。

### 6.2 State → Action：AgentLoop 规则

形式：

```text
当前 RunState + 外部结果 → 下一步 Action + 新 Event
```

位置：`src/my_agent/runtime/loop.py`

主要规则：

| 当前条件 | 下一步行为 |
|---|---|
| status 是 completed/failed/paused | 停止推进 |
| 存在未完成 ToolCall | 先处理工具，不调用模型 |
| turns 达到 max_turns | 写入 run.failed |
| 可以继续且没有待处理工具 | 调用模型 |
| 模型返回 ToolCall | 记录事件，回到循环处理工具 |
| 模型返回 final_text | 写入最终消息和 run.completed |
| 模型返回空响应 | 写入 run.failed |
| Provider 抛出异常 | 写入 model.failed 和 run.failed |
| Policy 要求审批 | 写入 approval_required 和 run.paused |
| Policy 拒绝 | 把拒绝结果回填给模型 |

Reducer 解释事实，AgentLoop 决定行为。这是最重要的职责边界。

## 7. 一次普通工具调用的状态变化

用户输入：

```text
调用 echo 返回 hello
```

### 7.1 开始

事件：

```text
run.started
```

状态：

```text
status = running
items = [user message]
turns = 0
```

### 7.2 第一轮模型

事件：

```text
turn.started
model.started
model.completed       包含 ToolCall(echo)
turn.completed
```

状态：

```text
status = running
turns = 1
items = [user message, echo ToolCall]
```

`unresolved_tool_calls()` 比较 ToolCall 与 ToolResult，发现 echo 还没有结果。

### 7.3 执行工具

事件：

```text
tool.proposed
tool.started
tool.completed
```

状态：

```text
items = [user message, echo ToolCall, echo ToolResult("hello")]
```

### 7.4 第二轮模型

事件：

```text
turn.started
model.started
model.completed       包含 final_text
message.completed
turn.completed
run.completed
```

最终状态：

```text
status = completed
turns = 2
output = 最终答案
```

这解释了为什么一次工具任务通常至少需要两轮模型：第一轮提出工具，第二轮读取工具结果并回答。

## 8. 高风险工具审批状态机

命令工具属于 R2。模型提出命令后：

```text
tool.proposed
→ PolicyEngine: REQUIRE_APPROVAL
→ tool.approval_required
→ run.paused
```

状态变为：

```python
RunState(
    status="paused",
    pending_tool_call=原始 ToolCall,
)
```

此时 Runtime 的硬规则是停止。模型不能通过输出“用户已经批准”绕过状态。

### 用户批准

```text
ApproveTool Command
→ tool.approved
→ tool.started
→ tool.completed
→ 继续模型循环
```

### 用户拒绝

```text
DenyTool Command
→ tool.denied
→ 生成错误 ToolResult
→ 继续模型循环
```

拒绝不一定导致整个 run 失败。模型可以根据错误 ToolResult 改用只读工具或向用户解释无法完成。

## 9. 崩溃恢复为什么成立

假设进程在下面这个位置退出：

```text
model.completed       已持久化 ToolCall
进程退出
tool.started          尚未发生
```

重启后：

1. EventStore 读取历史事件。
2. Reducer 重建 `RunState.items`。
3. `unresolved_tool_calls()` 发现 ToolCall 没有对应 ToolResult。
4. AgentLoop 再次进入工具处理流程。

系统不需要恢复原 Python 对象或内存队列。

但这里存在一个重要问题：如果外部工具已经产生副作用，进程却在写入 `tool.completed` 前退出，恢复后可能重复执行。

生产级实现需要：

- 每次工具调用拥有稳定 `call_id`；
- 副作用工具支持 idempotency key；
- 执行记录和业务提交尽可能原子化；
- 恢复前查询外部操作是否已经完成；
- 对不可幂等操作使用人工确认或补偿事务。

可靠性基础能力为每次调用生成稳定幂等键。支持幂等的副作用工具可在恢复时复用该键；不支持幂等的工具
若已有 `tool.started` 而没有最终结果，Runtime 会阻止自动重放并要求模型或人工处理不确定结果。

## 10. 每条事件后都要重算状态吗

不需要。要求是：

> 在根据状态作出下一步决策前，状态必须包含此前所有相关事件。

当前 Runtime 在关键决策点重新读取并重放事件，优先保证正确性：

```text
进入循环顶部
→ load events
→ reduce_events
→ 决定下一步
```

并不是每次写入 `model.started` 或 `tool.started` 都立即完整重放。

事件量增长后可以优化为：

```text
当前 State + 新 Event → 增量 State
```

同时定期保存快照：

```text
Snapshot at sequence 100
+ Event 101...130
→ 当前 State
```

无论怎样优化，事件仍然是最终事实源，快照和状态表只是可重建缓存。

## 11. 状态不变量

状态不变量是无论执行到哪里都必须成立的规则。它们比普通分支更适合写成测试。

当前项目应该长期守护这些不变量：

### 终态不再推进

```text
status=completed 或 failed
→ 不得继续调用模型或工具
```

### 暂停态不执行副作用

```text
status=paused
→ 必须等待 resume Command
```

### 工具结果必须能找到原调用

```text
ToolResult.call_id
→ 必须对应已有 ToolCall.call_id
```

### 一个 ToolCall 最多有一个最终结果

```text
同一 call_id
→ 不应同时出现多个 completed/failed/denied 结果
```

### 完成态必须有输出

```text
status=completed
→ output 不应为空
```

### 失败态必须有原因

```text
status=failed
→ error 不应为空
```

### 事件序号严格递增

```text
sequence = 1, 2, 3, ...
```

这些规则目前有一部分由代码和测试保证，后续应形成专门的状态机 invariant test suite。

## 12. 非法状态示例

以下状态应该被视为 Bug 或损坏数据：

```text
status=completed，但 output=None
```

```text
status=paused，但 pending_tool_call=None
```

```text
同一个 call_id 同时有 tool.completed 和 tool.failed
```

```text
run.completed 后又出现 model.started
```

```text
ToolResult 指向从未出现过的 call_id
```

当前 reducer 主要负责投影，还没有对所有历史非法序列做强校验。后续可以增加独立 `RunInvariantValidator`，避免让 reducer 同时承担投影和策略职责。

## 13. 乐观并发控制

EventStore 写入事件时接收 `expected_sequence`：

```text
调用方认为最新 sequence=8
数据库实际最新 sequence=9
→ 拒绝写入并抛出 ConcurrencyError
```

这能发现两个写者同时推进一条 run，避免事件被静默覆盖。

PostgreSQL 已通过事务级 advisory lock 串行化同一 run 的事件追加。多 worker 调度仍需要：

- run lease；
- worker owner；
- lease 到期和续租；
- 数据库事务锁；
- 重复消息去重。

## 14. Event Sourcing 与普通状态表的区别

### 普通状态表

```text
UPDATE runs SET status='paused'
```

只知道现在暂停，不知道为什么暂停、谁触发、等待哪个工具。

### Event Sourcing

```text
tool.approval_required
run.paused
```

Reducer 计算出 `status=paused` 和 `pending_tool_call`。

Event Sourcing 的代价是：

- 事件 Schema 要版本化；
- reducer 要兼容旧事件；
- 重放性能需要快照优化；
- 删除和隐私治理更复杂；
- 非法事件序列必须验证。

它不是“天然更高级”，而是本项目为了透明、恢复、审计和评测作出的选择。

## 15. 当前实现与目标形态

### Phase 0A 已实现

- Append-only AgentEvent；
- RunState reducer；
- 顶层 RunStatus；
- 未完成 ToolCall 检测；
- 人工批准/拒绝；
- SQLite/PostgreSQL EventStore adapter；
- expected_sequence 并发检查；
- 进程级事件重放。

### Phase 0B 已实现的可靠性基础

- 自动上下文压缩与可重放压缩事件；
- Provider 重试、退避、限流、超时和错误分类；
- 工具参数 JSON Schema 校验；
- 副作用幂等键和恢复防重；
- Alembic migration 与 PostgreSQL 同 run 事务锁。

### Phase 1.1 已实现

- 一个 Conversation 顺序关联多个独立 Run；
- Follow-up 在 completed/failed 尾部创建新 Run；
- Conversation 投影从 AgentEvent 重建；
- 有限的原始用户/助手历史进入新 Run，上一个 Run 的工具、审批和摘要不跨边界；
- SQLite/PostgreSQL migration、父链接唯一约束、REST/CLI 和 Trace 关联。

### 后续需要补充

- 显式 Action/Command 类型；
- 独立状态转换表或 transition policy；
- 状态不变量验证器；
- 状态快照；
- run lease 和多 worker 所有权；
- 事件 Schema migration；
- 投影重建工具；
- 状态机可视化和调试 UI。

## 16. 对照源码阅读

建议按下面顺序打开源码：

1. `src/my_agent/domain/events.py`
   - 查看 EventType 和 AgentEvent。
2. `src/my_agent/domain/models.py`
   - 查看 RunStatus、RunState、ToolCall、ConversationItem。
3. `src/my_agent/runtime/reducer.py`
   - 查看 Event 如何改变 State。
4. `src/my_agent/runtime/loop.py`
   - 查看 State 如何决定下一步 Action。
5. `src/my_agent/storage/protocol.py`
   - 查看事件持久化的稳定协议。
6. `src/my_agent/storage/sqlalchemy_store.py`
   - 查看 sequence 和 expected_sequence 如何落到数据库。
7. `tests/unit/test_runtime_loop.py`
   - 查看两轮工具、暂停、批准和拒绝的可执行例子。
8. `tests/contract/test_event_store.py`
   - 查看内存与数据库存储必须遵守的相同行为。

阅读时始终问两个问题：

```text
这段代码是在解释已经发生的 Event？
还是在根据当前 State 决定下一步 Action？
```

如果一段代码同时做两件事，通常说明职责边界开始混乱。

## 17. 自测题

### 问题一

模型返回 ToolCall 后，为什么不能立刻再次调用模型？

答案：因为 ToolCall 还没有对应 ToolResult。AgentLoop 必须先执行、拒绝或暂停该工具。

### 问题二

用户拒绝工具后，为什么仍要生成 ToolResult？

答案：模型已经产生 ToolCall，下一轮必须收到对应结果。拒绝原因就是错误 ToolResult。

### 问题三

RunState 是否应该直接作为唯一数据库记录？

答案：可以缓存，但不能成为唯一事实源，否则无法完整审计和重放原因。

### 问题四

`model.started` 后是否必须立即重算状态？

答案：不一定。下一次依赖状态的决策前包含该事件即可，而且当前 RunState 并不投影 model.started。

### 问题五

EventStore 能否自动解决外部工具重复副作用？

答案：不能。仍然需要稳定 call_id、幂等键、外部状态查询或补偿机制。

## 18. 一句话检查清单

修改状态管理代码前，检查：

- 新行为是否有明确事件？
- 事件是否描述已发生事实？
- reducer 是否保持确定性和无副作用？
- AgentLoop 是否只根据可验证状态推进？
- 非法转换是否会被拒绝或测试发现？
- 崩溃恢复是否会重复外部副作用？
- 新字段是否需要事件 Schema 版本？
- 状态是否可以从事件完全重建？

做到这些，状态管理才真正承担“控制 Agent 行为并提供可恢复证据”的作用。
