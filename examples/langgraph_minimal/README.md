# 最简 LangGraph Agent

阅读 `agent.py`，观察一次真实的「模型 → 工具 → 模型」循环。

示例使用 DeepSeek 的 Chat Completions 接口和一个加法工具。`langchain-openai` 负责模型接入，
LangGraph 负责节点调度、状态消息合并和条件跳转。依赖安装在本目录的 `.venv` 中。

## 运行

在 PowerShell 中：

```powershell
cd D:\my-agent\examples\langgraph_minimal
uv run python agent.py
```

首次运行会安装依赖。示例优先读取现有的 `MY_AGENT_DEEPSEEK_API_KEY`，也接受 `DEEPSEEK_API_KEY`。
每次运行会请求真实的 DeepSeek API，产生相应的调用费用。

如果当前终端没有密钥，可只为当前 PowerShell 会话设置（把示例值替换成自己的密钥）：

```powershell
$env:DEEPSEEK_API_KEY = "你的 DeepSeek API 密钥"
uv run python agent.py
```

更换问题：

```powershell
uv run python agent.py "请用工具计算 123 + 456。"
```

## 预期过程

模型的具体措辞可能变化，典型输出如下：

```text
用户：请用工具计算 37 + 58。

[节点：model]
AI Message
Tool Calls: add(a=37, b=58)

[节点：tools]
Tool Message
95

[节点：model]
AI Message
37 + 58 = 95。
```

输出来自各节点的实际返回值。`stream_mode="updates"` 展示节点进度，并非逐 Token 输出。

## 对照源码理解

| 源码 | 职责 |
|---|---|
| `@tool def add(...)` | 我们定义工具功能；装饰器生成模型可理解的工具描述 |
| `model.bind_tools([add])` | 告诉模型有哪些工具；此时还没有执行工具 |
| `MessagesState` | LangGraph 提供的消息状态，会追加新消息 |
| `call_model` | 我们定义的模型节点，调用模型并返回一条新回复 |
| `ToolNode([add])` | 框架提供的工具节点，执行 tool_calls 并生成对应的工具结果消息 |
| `tools_condition` | 框架提供的条件路由，有工具调用则进入 tools，否则结束 |
| `add_edge("tools", "model")` | 工具执行完后，再调用模型 |
| `graph.compile()` | 将节点和边编译成可执行的图 |

流程结构：

```text
START → model ── 没有工具调用 ──→ END
          │
          └── 有工具调用 → tools ──┘（回到 model）
```

示例只演示最小工具闭环。没有配置 checkpointer，因此消息只在本次运行中保留；
审批、进程恢复、沙箱、长期记忆也需要后续单独接入。为了聚焦这个闭环，示例关闭模型思考模式。

官方参考：

- [LangGraph Quickstart](https://docs.langchain.com/oss/python/langgraph/quickstart)
- [DeepSeek Tool Calls](https://api-docs.deepseek.com/guides/tool_calls/)
