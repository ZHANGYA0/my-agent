# 领域词汇与命名约定

本文定义代码中的规范领域名称。名称必须同时表达所属边界和生命周期，避免仅使用 `Item`、`View`、
`Container` 或 `Signal` 等脱离上下文后无法判断职责的词。

## 核心边界

| 前缀 | 表达的内容 | 典型类型 |
|---|---|---|
| `Conversation` | 用户可见的连续会话及其可重建投影 | `ConversationMessage`、`ConversationProjection` |
| `Run` | 一次独立 Runtime 状态机执行 | `RunState`、`RunBudget` |
| `Context` | 从事实中选择、压缩并组装模型上下文的策略 | `ContextBuilder`、`ContextCompactor` |
| `ModelInput` | Provider 无关、实际送入模型输入序列的条目 | `ModelInputItem` |
| `ModelProvider` | 模型 adapter 确实实现的协议能力 | `ModelProviderCapabilities` |
| `Tool` | 模型可请求、Policy 可审批、Runtime 可执行的工具契约 | `ToolSpec`、`ToolCall` |

`ConversationMessage` 是事件投影出的用户可见消息；`ModelInputItem` 则是模型输入序列中的统一条目，
还可以表达工具调用、工具结果和不可信压缩摘要。二者不能互换命名。

## 后缀约定

- `Event`：已经发生并追加到事实流中的不可变事实。
- `State`：由事实重放得到、供状态机决策的当前状态。
- `Projection`：可从事实重建的派生查询模型。
- `Request` / `Response`：跨端口调用的输入和输出。
- `Result` / `Outcome`：一次操作已经完成后的结果。
- `Decision`：Policy、路由等确定性判断。
- `Spec` / `Definition` / `Options`：契约、声明或配置。

## 第一批规范名称与兼容入口

| 规范名称 | 旧兼容名称 |
|---|---|
| `ModelInputItem` | `ConversationItem` |
| `ConversationToolGrant` | `SessionAuthorization` |
| `ConversationRunProjection` | `RunSummary`、`ConversationRun` |
| `ApplicationComponents` | `RuntimeContainer` |
| `ModelProviderCapabilities` | `ModelCapabilities` |
| `ModelRoutingDecision` | `ModelRouteSignal` |
| `EvalRunProjection` | `EvalRunView` |
| `storage.in_memory_event_store` | `storage.memory` |

旧名称仅用于兼容既有 Python 导入；新代码、测试和文档必须使用规范名称。类名不进入 AgentEvent、
数据库或 API JSON，因此本批调整不改变持久化和网络协议。删除兼容入口需要独立版本计划，不能在普通
功能提交中直接移除。

## 暂不变更的协议字段

`RunState.items`、`ModelRequest.items`、`ContextCompactionResult.replacement` 和
`ToolExecutionContext.session_authorizations` 暂时保持原序列化字段名。字段重命名可能影响 API、事件重放
或外部调用方，必须在后续独立里程碑中通过别名、Schema 版本和兼容测试迁移。
