# 代码阅读指南

这份文档不是 API 手册，而是一条源码阅读路线。目标是让第一次接触 Agent Runtime 的人能够回答：

- 一条用户输入从哪里进入？
- 模型为什么会被调用多次？
- 工具是谁批准并执行的？
- 进程退出后为什么还能恢复？
- DeepSeek/OpenAI SDK 的边界在哪里？

## 先记住四个对象

阅读代码前只需要理解下面四个概念：

| 对象 | 含义 | 源码 |
|---|---|---|
| `AgentEvent` | 已经发生且不可修改的一条事实 | `domain/events.py` |
| `RunState` | 通过重放事件计算出的当前状态 | `domain/models.py` |
| `AgentLoop` | 决定下一步调用模型、工具、暂停还是结束 | `runtime/loop.py` |
| `ModelProvider` | 把统一请求翻译成具体厂商 API | `models/protocol.py` |

最重要的关系是：

```text
AgentEvent[] --reduce_events()--> RunState --AgentLoop--> 新 AgentEvent
```

状态不是另一份独立数据。事件是事实，状态是事件的计算结果。

## 推荐阅读顺序

### 第一步：从 CLI 看入口

打开 `src/my_agent/apps/cli.py`，找到 `run()`。

它只做四件事：

1. 读取命令行参数。
2. 创建 `Settings`。
3. 通过 `build_container()` 装配系统。
4. 调用 `AgentService.start()` 并打印结果。

这里没有 Agent 决策代码。将来更换前端，不需要复制 Agent 逻辑。

### 第二步：看组合根

打开 `src/my_agent/composition/bootstrap.py`。

`build_container()` 把具体实现组装到一起：

```text
Settings
  ├─ Provider: Demo / OpenAI / DeepSeek
  ├─ EventStore: SQLite / PostgreSQL
  ├─ Sandbox: LocalProcessSandbox
  ├─ Tools: echo / read / write / command
  ├─ Policy: DefaultPolicyEngine
  └─ AgentLoop
```

这是唯一应该同时认识所有具体 adapter 的模块。核心层不应该自行创建 DeepSeek client 或数据库。

### 第三步：看应用服务

打开 `src/my_agent/application/service.py`。

`AgentService.start()` 消费 Runtime 返回的异步事件流。run 达到完成、失败或暂停后，它重新读取事件，
调用 reducer，并返回：

```text
RunView
  ├─ state   当前投影状态
  └─ events  完整执行证据
```

### 第四步：重点阅读 AgentLoop

打开 `src/my_agent/runtime/loop.py`，按下面顺序阅读：

1. `start()`：创建 run 并写入 `run.started`。
2. `_continue()`：核心 while 循环。
3. `_handle_call()`：检查工具和权限。
4. `_execute_call()`：真正调用工具。
5. `_record()`：带并发检查地追加事件。
6. `resume()`：处理批准或拒绝后重新进入 `_continue()`。

`_continue()` 的逻辑可以缩写为：

```text
重放事件得到状态
  │
  ├─ 已完成/失败/暂停 -> 返回
  │
  ├─ 有未完成工具 -> 权限判断 -> 执行或暂停 -> 回到循环顶部
  │
  ├─ 达到最大轮数 -> 失败
  │
  └─ 组装上下文 -> 调用模型
       ├─ 返回工具 -> 记录调用 -> 回到循环顶部
       ├─ 返回文本 -> 完成
       └─ 空响应/异常 -> 失败
```

模型调用次数不是固定的。每得到一批工具结果，模型通常还需要再运行一轮决定下一步。

## 跟踪一次真实工具调用

执行：

```powershell
uv run my-agent run "/echo hello" --show-events
```

### 第一轮模型

`DemoProvider` 返回：

```text
ToolCall(call_id=..., name="echo", arguments={"text": "hello"})
```

AgentLoop 记录 `model.completed`，reducer 将它转换成 `ConversationItem.tool_call`。

### 工具阶段

下一次循环通过 `unresolved_tool_calls()` 发现这个调用还没有结果：

```text
tool.proposed
→ ToolRegistry.get("echo")
→ PolicyEngine.evaluate(...)
→ tool.started
→ EchoTool.execute(...)
→ tool.completed
```

reducer 把 `tool.completed` 转成 `ConversationItem.tool_result`。

### 第二轮模型

`ContextBuilder` 将 user message、tool_call 和 tool_result 一起交给 Provider。模型看到工具结果后返回
最终文本，于是 Runtime 写入：

```text
message.completed
turn.completed
run.completed
```

## 暂停和恢复怎么工作

`run_command` 是 R2 工具。默认权限引擎返回 `REQUIRE_APPROVAL`：

```text
tool.approval_required
run.paused
```

此时 `_continue()` 不再执行任何代码。用户调用 `resume` 后：

- `approve`：记录 `tool.approved`，执行原 ToolCall，再继续模型循环。
- `deny`：记录 `tool.denied`，把拒绝原因作为错误 ToolResult 回填，再继续模型循环。

Pending ToolCall 存在事件中，不依赖原 Python 进程的内存。

## reducer 为什么重要

打开 `src/my_agent/runtime/reducer.py`。

`reduce_events()` 是整个恢复机制的核心。它应该保持纯粹：

- 不请求模型。
- 不读写数据库。
- 不执行工具。
- 相同事件永远得到相同状态。

例如 `tool.completed` 不直接修改某个数据库状态行，而是在重放时增加一条
`ConversationItem.tool_result`。模型下一轮需要的历史由此自然恢复。

## Provider 在哪里结束

统一协议位于 `src/my_agent/models/protocol.py`：

```python
class ModelProvider(Protocol):
    @property
    def name(self) -> str: ...

    async def generate(self, request: ModelRequest) -> ModelResponse: ...
```

DeepSeek adapter 的链路是：

```text
ModelRequest
→ OpenAIResponsesProvider._to_openai_item()
→ AsyncOpenAI(base_url="https://api.deepseek.com")
→ DeepSeek API
→ function_call / output_text
→ ToolCall / ModelResponse
```

离开 adapter 后不再出现 OpenAI SDK 类型。项目使用了成熟 HTTP/SDK，但 Agent 循环仍由自己控制。

## 权限和 Sandbox 的区别

打开：

- `src/my_agent/policy/default.py`
- `src/my_agent/sandbox/local.py`

权限回答“是否允许执行”，Sandbox 回答“执行后最多能影响什么”。

当前 `LocalProcessSandbox` 提供：

- 不经过 shell。
- cwd 不得逃逸 workspace。
- 不继承全部宿主环境变量。
- 超时终止。
- 输出截断。

它仍与宿主机共享用户权限和系统调用，因此不是强安全容器。代码中的类注释明确保留了这一假设。

## 测试也是可执行说明

建议在源码之后阅读测试：

| 想理解什么 | 测试文件 |
|---|---|
| 两轮工具调用 | `tests/unit/test_runtime_loop.py` |
| 暂停、批准、拒绝 | `tests/unit/test_runtime_loop.py` |
| DeepSeek 默认配置 | `tests/unit/test_deepseek_provider.py` |
| OpenAI 格式转换 | `tests/unit/test_openai_provider.py` |
| 文件越界和 Sandbox | `tests/unit/test_tools_and_sandbox.py` |
| SQLite/内存存储一致性 | `tests/contract/test_event_store.py` |
| 框架不能进入核心层 | `tests/architecture/test_dependencies.py` |
| 密钥不能进入源码 | `tests/architecture/test_no_secrets.py` |
| HTTP 完整链路 | `tests/integration/test_api.py` |

## 修改代码时从哪里下手

- 改循环策略：`runtime/loop.py`，同时增加事件和回放测试。
- 改当前状态含义：`domain/models.py` 和 `runtime/reducer.py`。
- 接新模型：新增 `models/providers/*.py`，不要改 AgentLoop。
- 接新工具：实现 `AgentTool` 并在组合根注册。
- 改审批规则：实现或修改 `PolicyEngine`，不要写进工具。
- 换强 Sandbox：实现 `SandboxBackend`，`RunCommandTool` 不需要变化。
- 换前端：调用现有 FastAPI，核心 Runtime 不需要变化。

如果一次改动同时要求修改多个无关模块，应先检查是否把具体框架细节泄漏进了核心协议。
