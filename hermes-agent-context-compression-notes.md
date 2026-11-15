# Hermes Agent 上下文压缩方案讨论记录

记录日期：2026-09-24\
核对版本：NousResearch/hermes-agent `main`，commit `a25cf4d77d46733767b91d5a410e701f4596541e`

## 讨论范围

本文记录对 Hermes Agent 最新上下文压缩实现的阶段性理解，重点是：

- 当前是否存在 Agent loop 内外两层压缩；
- 两层分别如何判断上下文压力；
- loop 外的 Gateway Session Hygiene 是否有充分、合理且不可替代的存在理由；
- 哪些内容已经由最新代码确认，哪些仍只是解释或推测。

## 已由最新代码确认的事实

### 1. 当前确实存在两层压缩触发与编排

两层不是两套不同的摘要算法，最终都复用 Hermes 的 ContextCompressor / `_compress_context`。区别主要是调用位置、阈值和故障处理方式。

```text
Gateway 收到消息
    ↓
从 state.db 加载已有历史
    ↓
Gateway Session Hygiene（Agent 启动前）
    ↓
创建或取得 Agent
    ↓
追加本轮用户消息
    ↓
turn-start preflight
    ↓
Agent loop：每次 API 前检查 → 模型调用 → 工具执行 → 工具结果后检查
```

### 2. Agent 内层采用 usage anchor + 新增消息估算

当前实现不再只是读取滞后的 `last_prompt_tokens`。

usage anchor 保存：

- provider 返回的 `prompt_tokens`；
- provider 返回的 `completion_tokens`；
- 当时已被计价的消息边界 `base_count`；
- 边界消息的 role 和内容指纹。

当前压力大致按下面的方式计算：

```text
上一次 provider 精确 prompt_tokens
+ 上一次 provider 精确 completion_tokens
+ usage anchor 之后新增消息的粗略估算
```

因此，模型发起工具调用后新返回的工具结果会进入 delta 估算，不需要等待下一次模型请求成功后才知道它占用了多少上下文。

如果消息边界或指纹不再匹配，anchor 会失效，代码退回完整请求估算，而不是继续相信错误边界。

### 3. Agent 内层有多个压缩检查点

最新代码至少包含：

1. turn-start preflight；
2. 每次模型调用前的 pre-API pressure gate；
3. 工具结果返回后的 post-tool gate；
4. provider 明确报告 context overflow 后的响应式恢复。

其中 post-tool 路径会优先使用 usage anchor，因此正常的大工具结果应当能够被及时计入。

### 4. 无有效 anchor 时，内层可能故意等待一次 provider 真实计数

当前 built-in compressor 对未锚定的完整上下文粗估采取保守策略：粗估超过阈值时，某些情况下会暂缓主动压缩，先等待一次 provider 的真实 usage。

这是代码中的明确策略，不是实现遗漏。其意图是避免本地粗估误差造成不必要的压缩和 prompt-cache 破坏。

但这也意味着：没有有效 anchor 的超大会话可能先产生一次 provider 请求，之后才由真实 usage 或 overflow recovery 决定是否压缩。

### 5. Gateway Session Hygiene 在 Agent 启动前运行

Gateway 先从 `state.db` 加载已有 transcript，再执行 hygiene，之后才准备本轮用户消息并进入 Agent。

Gateway hygiene 当前的主要触发条件是：

```text
已有历史的 token 压力 >= 模型上下文窗口的 85%
或
已有历史消息数 >= hygiene_hard_message_limit
```

当前默认 `hygiene_hard_message_limit` 为 5000。

### 6. Gateway hygiene 的 token 来源顺序

最新代码按以下顺序取值：

1. `session_entry.last_prompt_tokens > 0` 时直接使用这个 provider 实际值；
2. 否则尝试读取 session row 中持久化的 usage anchor，并计算精确值加增量；
3. 再否则对完整历史进行粗略估算。

这意味着 Gateway hygiene 本身并不总是采用最完整的“精确锚点 + 新增消息 delta”。如果 `last_prompt_tokens` 为正但 transcript 在其后又增长，它仍可能使用滞后的精确值。真正稳定处理增量工具结果的是 Agent 内层。

### 7. Gateway 还有消息数量级的 payload 兜底

如果 hygiene 没有成功落地，而历史超过硬消息数限制，Gateway 可以只向本轮 Agent 提供：

```text
开头的 setup 行 + 最近消息尾部
```

数据库中的完整 transcript 不会因此被删除或改写。这属于发送负载的临时上限，不是正常的摘要压缩。

## 关于旧问题的修正

早期 Hermes 的实现确实存在一次调用的 token 统计滞后：工具结果返回后，post-tool 判断可能继续使用上一次 provider usage，并假设下一次模型调用成功后会获得包含工具结果的新 usage。

当前代码已经通过 usage anchor + appended-message delta 修复了正常工具结果漏算问题。因此，不能再用“loop 内不会估算新工具结果”解释最新版本为什么仍需要 Gateway hygiene。

## 当前能够提出的外层价值

从最新代码能直接观察到的外层差异包括：

- 在创建 Agent、追加本轮用户消息和进入 loop 之前处理数据库历史；
- 使用独立的 85% 灾难阈值；
- 在无 usage/anchor 时仍可依据完整历史粗估触发；
- 有 Gateway 专属的 5000 条消息硬阈值；
- hygiene 失败时可以临时限制本轮模型输入的消息数量；
- 拥有独立的压缩锁、失败 cooldown、异步 worker、turn-hold 和提交 fence 管理。

这些事实说明它是一个独立的 Gateway 会话恢复/限流边界，而不是普通 Agent 压缩的简单复制。

## 目前仍未得到有说服力解释的问题

截至当前讨论，还没有找到一个足够明确、由最新代码或真实最新故障证明、并且只能由 loop 外层解决的 bad case。

尤其是：

1. Agent turn-start preflight 本身就在第一次 provider 调用之前执行。
2. pre-API gate 会在每次模型请求前重新计算压力。
3. post-tool gate 会把最新工具结果作为 usage-anchor delta 计入。
4. provider overflow 还有响应式压缩恢复。
5. 因此，“数据库中已经存在一个大工具结果”原则上也应被 Agent turn-start preflight 看见。

此前给出的“无 anchor 时内层可能等待一次真实 usage”只能说明外层可以避免一次冒险请求，但尚不足以证明必须在 loop 外另建一层；同样的 fail-closed 策略理论上也可以直接放进统一的 turn-start preflight。

5000 条消息硬阈值和 payload bound 是 Gateway 当前独有的行为，但这也只是说明当前代码把职责放在了 Gateway，并不能单独证明该职责在架构上必须位于 loop 外。

## 阶段性结论

当前可以确定：

> 最新 Hermes 确实有 Gateway 外层和 Agent 内层两层压缩触发。Agent 内层已经具备精确 usage anchor、增量估算、turn-start、pre-API、post-tool 和 overflow recovery，正常情况下不需要外层帮助计算大型工具结果。

当前尚不能确定：

> Gateway hygiene 是否仍有一个在最新架构下不可被 Agent turn-start/pre-API 逻辑替代的必要场景。

较谨慎的评价是：

> Gateway hygiene 目前更像历史事故演化出的 defense-in-depth、Gateway 专属会话限流和独立故障域，而不是已经证明逻辑上不可缺少的第二套压缩机制。要进一步论证其必要性，需要找到最新版本中能够绕过或无法进入 Agent preflight 的真实执行路径、测试用例或故障记录。

## 后续继续讨论时应核对的问题

1. 哪些 Gateway 路径会加载 transcript，但不会执行标准 `build_turn_context` / turn-start preflight？
2. 无 anchor 时的 `should_defer_preflight_to_real_usage`，是否会在明显超过整个 context window 时仍然放行？对应测试是什么？
3. Gateway 的 `last_prompt_tokens` 优先于 persisted usage anchor 是否可能漏掉异常中断后新增的持久化消息？
4. 5000 条消息硬限制为什么没有下沉为所有入口共享的 turn-start 规则？
5. payload bound 是否只是避免 Python/序列化/Provider 请求体层面的风险，而非 token-window 风险？
6. 是否存在最新的回归测试，能够证明删除 Gateway hygiene 后某个会话无法被 Agent 内层恢复？

## 代码来源

- Gateway hygiene：<https://github.com/NousResearch/hermes-agent/blob/a25cf4d77d46733767b91d5a410e701f4596541e/gateway/run_turn.py>
- Usage anchor：<https://github.com/NousResearch/hermes-agent/blob/a25cf4d77d46733767b91d5a410e701f4596541e/agent/usage_anchor.py>
- Turn-start compaction：<https://github.com/NousResearch/hermes-agent/blob/a25cf4d77d46733767b91d5a410e701f4596541e/agent/turn_context_compaction.py>
- Pre-API / post-tool compression：<https://github.com/NousResearch/hermes-agent/blob/a25cf4d77d46733767b91d5a410e701f4596541e/agent/turn_preflight.py>
- Pre-API gate：<https://github.com/NousResearch/hermes-agent/blob/a25cf4d77d46733767b91d5a410e701f4596541e/agent/turn_preflight_gate.py>
