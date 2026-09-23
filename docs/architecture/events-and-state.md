# 事件、状态与暂停恢复

如果你对状态机、Reducer 或 Event Sourcing 还不熟悉，建议先阅读
[Agent 状态管理：从概念到源码](state-management.md)。本章侧重事件存储、恢复和工程边界。

## 为什么事件是事实源

只保存最终 `RunState` 很容易，但会丢失“为什么变成这样”。本项目保存每一步事实，例如模型开始、
模型返回工具请求、权限要求批准、工具成功或失败。`RunState` 是这些事件的投影，可以随时重建。

这带来四个直接收益：

- 调试：能定位到底是模型、策略、工具还是恢复过程出错。
- 恢复：进程退出后，读取事件即可继续。
- 评测：同一次运行有完整步骤和成本依据。
- 演进：可以用新的 reducer 重放旧运行，验证状态语义。

## 典型事件序列

```text
run.started
turn.started
model.started
model.completed       # 包含一个 tool_call
turn.completed
tool.proposed
tool.started
tool.completed
turn.started
model.started
model.completed       # 包含 final_text
message.completed
turn.completed
run.completed
```

## Conversation 与 Follow-up

一个 Conversation 可以顺序包含多个 Run。首个 Run 的 `conversation_id` 与 `run_id` 相同；后续消息
创建新的 Run，并在 `run.started` 事件信封中以 `parent_run_id` 指向前一个 Run。这样每个 Run 的终态
仍不可逆，而连续对话可以从同一会话下的全部 AgentEvent 重建。

Conversation 投影只把每个 `run.started.payload.input` 和助手 `message.completed` 作为跨 Run 的可见
消息。Follow-up 的模型上下文会额外附带这些消息对应的原始 `tool_call` / `tool_result` /
`reasoning`，所以追问能回忆已经执行过的工具；这些项只进入 Prompt，不会变成当前 Run 的待执行
调用，也不会继承审批状态。当前默认选择最近 20 条先前消息。

数据库对非空 `parent_run_id` 建唯一索引，阻止两个并发 Follow-up 从同一父 Run 分叉。投影按父链接
排序，不依赖主机时钟或数据库返回顺序。

高风险工具会变成：

```text
tool.proposed
tool.approval_required
run.paused
...用户稍后批准...
tool.approved
tool.started
tool.completed
...继续下一轮...
```

## 并发控制

`EventStore.append` 接收 `expected_sequence`。如果读取时最新序号是 8，而另一个写者已写入第 9 条，
原写者再按 8 写入会收到 `ConcurrencyError`，而不是静默覆盖。

PostgreSQL adapter 还会在事务内按 `run_id` 获取 advisory lock，使同一 run 的 sequence 分配串行化。
跨 worker 的 run 租约、所有权和心跳仍属于调度阶段。

## Payload 与隐私

事件 Payload 必须是 JSON 兼容数据。当前会记录对话内容、工具参数和输出，便于完整重放；这也意味
着生产环境必须增加字段级脱敏、保留期限和敏感工具输出策略。不能把 tracing 打开等同于已经解决
隐私治理。

## 上下文压缩事件

事件 `context.compacted` 记录：

- 被压缩的事件或对话项范围；
- 触发原因和压缩前后 Token 估算；
- 压缩器版本、模型和公开 Prompt 版本；
- 结构化摘要；
- 校验结果和回退原因。

Runtime 会按配置阈值自动触发压缩，并由 Reducer 在重放时应用替换项。压缩失败会写入
`context.compaction_failed` 并保留完整上下文。
