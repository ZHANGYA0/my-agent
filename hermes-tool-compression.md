# Hermes Agent 工具压缩机制：实现、边界、问题与改进方案

> 校对基线：NousResearch/hermes-agent `main`，提交 [`be59f0411e8fffa1e6f48425f7885c5c6badb705`](https://github.com/NousResearch/hermes-agent/commit/be59f0411e8fffa1e6f48425f7885c5c6badb705)\
> 校对日期：2026-09-24\
> 核心实现：`agent/context_compressor.py`

## 1. 摘要

Hermes Agent 的工具压缩由 `_prune_old_tool_results` 实现，是完整上下文压缩之前的确定性预处理阶段。它不调用 LLM，主要负责：

- 对重复工具结果去重；
- 将旧工具结果改写成一行式摘要；
- 在保持 JSON 合法的前提下截断旧工具调用参数；
- 退休历史截图和图片载荷；
- 当近期尾部本身过大时，对保护区内的工具内容实施压力降级。

完整压缩的执行顺序是：

```text
原始消息
  ↓
工具压缩 _prune_old_tool_results
  ↓
重新计算正式摘要范围 compress_start / compress_end
  ↓
LLM 对中段消息生成会话摘要
  ↓
组装：保留头部 + 会话摘要 + 近期尾部
```

这套设计优先解决的是“请求必须能够继续发送”，而不是在给定 token 预算下实现全局信息价值最大化。由于工具压缩发生在 LLM 摘要之前，LLM 看不到已经被工具压缩删除的原始细节；同时工具压缩和会话摘要分别计算自己的保护边界，因此两者并不是联合优化的。

## 2. 消息模型

Hermes 中的“一条消息”是 API transcript 中的一行，不等于一次人类对话。

一次工具交互通常至少占两条消息：

```text
[0] user       请检查测试
[1] assistant  tool_call terminal，id=c1
[2] tool       tool_call_id=c1，完整终端输出
[3] assistant  tool_call read_file，id=c2
[4] tool       tool_call_id=c2，完整文件内容
[5] user       修复这个问题
```

其中：

- assistant 的 `tool_calls` 消息算一条；
- 每个 tool result 又各算一条；
- 一次包含多个并行工具的业务回合可能占据多条 transcript 消息。

工具结果通常只有 `tool_call_id` 和 `content`，没有工具名称和原始参数。因此压缩器首先建立：

```text
tool_call_id → (tool_name, raw_arguments)
```

这样在处理工具结果时，才能知道它来自 `terminal`、`read_file`、`skill_view` 还是其他工具，并生成对应的一行式摘要。

函数会先复制消息列表，在副本上完成改写，不直接修改传入对象。只有完整压缩或 Proactive prune 的外层流程决定提交时，改写结果才会原子持久化。这样压缩失败、取消或数据库提交失败时，原始活跃上下文仍然可用。

## 3. 工具压缩与 LLM 摘要的关系

工具压缩先执行，LLM 摘要后执行：

```python
messages, pruned_count = self._prune_old_tool_results(...)
compress_start, compress_end = self._compress_window(messages)
turns_to_summarize = messages[compress_start:compress_end]
summary = self._generate_summary(turns_to_summarize)
```

因此，假设原始终端结果为：

```text
第 173 行失败：DatabaseError: lock timeout
连接池占用 100/100
建议检查未释放事务
……其余 20,000 字符
```

工具压缩可能先将其变成：

```text
[terminal] ran `pytest` -> exit 1, 420 lines output
```

随后摘要模型只能看到这一行，无法再从原始工具正文中提取：

- `DatabaseError: lock timeout`；
- `db.py:173`；
- 连接池 100/100；
- 检查未释放事务的建议。

所以工具摘要主要保留的是操作账本和控制流，不是工具结果的完整语义。

源码调用顺序见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L5279-L5305)。

## 4. `_prune_old_tool_results` 完整流水线

```text
输入消息
  │
  ├─ 复制顶层消息
  ├─ 建立 tool_call_id → 工具名称/参数索引
  ├─ 计算 prune_boundary
  │
  ├─ Pass 1：重复工具结果去重
  ├─ Pass 2：旧工具结果语义摘要化
  ├─ Pass 3：旧工具调用参数结构化截断
  ├─ Pass 3.5：历史工具图片退休
  └─ Pass 4：保护尾部超预算时强制降级
```

一次调用会依次尝试所有适用 Pass，不会因为 Pass 1 已经释放了足够 token 就停止。Pass 内部会跳过不符合条件的消息，但 Pass 之间没有“重新低于阈值即结束”的判断。

完整压缩通常执行 Pass 1、2、3、3.5 和条件性的 Pass 4；Proactive prune 执行 Pass 1、2、3 和 3.5，但通常不执行 Pass 4，因为它不传递尾部 token 预算。

核心实现见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L2978-L3147)。

## 5. Pass 1：重复工具结果去重

压缩器从新到旧扫描字符串类型的工具结果。对于长度至少 200 字符的结果，计算：

```python
hashlib.md5(content).hexdigest()[:12]
```

如果更新位置已经出现相同指纹，旧结果替换成：

```text
[Duplicate tool output — same content as a more recent call]
```

该 Pass 不受尾部保护边界限制，因为实现认为更新位置仍保留同样内容，所以去重近似无损。

### 5.1 当前实现的不足

占位符没有说明：

- 与哪个 `tool_call_id` 相同；
- 与哪个工具调用相同；
- 更新副本位于哪条消息；
- 如何恢复原始内容。

模型仍可通过旧消息保留的 `tool_call_id` 判断这个占位符属于哪个旧工具调用，但无法知道它具体引用哪个更新结果。

此外，去重完成后还会执行 Pass 2。如果最新重复副本也位于旧区，它随后可能被压成一行摘要，因此最终活跃上下文中可能没有任何完整副本。

实现只比较截断为 12 位十六进制的 MD5 指纹，没有在命中后再次比较全文，理论上还存在 48-bit 哈希碰撞误判。

更可靠的占位符应类似：

```text
[Duplicate terminal result — identical to tool_call_id=c17,
message_id=782, original size 12,443 chars]
```

实现上应使用 `hash → 完整内容、tool_call_id、message_id、tool_name` 的索引，并在哈希命中后执行全文相等确认。

## 6. Pass 2：旧工具结果语义摘要化

Pass 2 只处理 `prune_boundary` 之前的工具结果，并跳过：

- 非 tool 消息；
- 空内容；
- 已经是 Duplicate 或 screenshot 占位符的内容；
- 已经识别为摘要 stub 的内容；
- 长度不超过 `min_prune_chars` 的内容；
- 受到近期 Skill 保护的 `skill_view` 结果。

完整压缩默认门槛为 200 字符；Proactive prune 默认将门槛提高到 8,000 字符。

工具专用摘要主要保留以下信息：

| 工具 | 一行摘要保留内容 |
|---|---|
| `terminal` | 命令预览、退出码、输出行数 |
| `read_file` | 文件路径、起始行、原结果字符数 |
| `write_file` | 写入路径、输入内容行数 |
| `search_files` | 搜索目标、pattern、路径、匹配数 |
| `patch` | patch 模式、路径、结果长度 |
| Browser 系列 | 工具名、URL 或 ref、结果长度 |
| `web_search` | query、结果长度 |
| `web_extract` | URL、额外 URL 数、结果长度 |
| `delegate_task` | goal 预览、结果长度 |
| `execute_code` | 代码预览、输出行数 |
| `skill_view` | Skill 名、原长度、必要时的重载标记 |
| `clarify` | 用户回答前缀，或“asked user a question” |
| 未识别工具 | 工具名、前两个参数、结果长度 |

这些摘要能防止模型忘记“做过什么”“成功还是失败”，但很难保留“工具究竟发现了什么”。如果关键错误或结论没有被后续 assistant 消息复述，它可能退出当前活跃上下文，只能从数据库历史中恢复。

专用摘要表见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L1641-L1854)。

## 7. `clarify` 用户决策处理

`clarify` 是特殊工具，因为结果中可能包含用户刚刚作出的关键决定。实现会解析：

```json
{"user_response": "选择 PostgreSQL"}
```

也支持批量问题中的 `responses[].user_response` 和多选列表，最终生成：

```text
[clarify] user responded: "选择 PostgreSQL"
```

但摘要总长度被限制在 199 字符以内，超过后直接保留前缀并追加：

```text
...[truncated]
```

199 的目的在于严格小于普通工具结果 200 字符的清理门槛，使该结果以后不会被重复摘要。但它意味着较长用户回答、批量问题中靠后的答案可能丢失。

如果 `clarify` 仍位于保护尾部，Pass 2 不会处理，完整回答会暂时保留；一旦落入旧区或进入压力降级，才会受到该限制。

更合理的方案是按问题结构化保留每个选择，将自由文本单独限长，并附带 `tool_call_id`、`message_id` 和恢复指针，而不是对整个序列化回答截取前 199 字符。

实现见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L1710-L1746)。

## 8. Skill 幽灵状态保护

如果模型之前调用：

```text
skill_view(name="pdf")
```

但压缩后只剩：

```text
[skill_view] name=pdf (48,201 chars)
```

模型可能仍认为 Skill 指令已经加载，而真正指令已经不在上下文中，这被称为幽灵 Skill 状态。

Hermes 使用三层防御：

1. **近期保护**：最近 10 条 transcript 消息内加载、位于保护尾部、或被尾部用户消息点名的 Skill，普通 Pass 2 不压缩其完整 body。
2. **重载标记**：超过 5,000 字符的 `skill_view` body 被压缩时，加入：

   ```text
   [SKILL_PRUNED: content lost in compression;
   reload with skill_view(name='pdf')]
   ```

3. **确定性重注入**：如果摘要 LLM 把标记改写或遗漏，程序会在最终摘要的 `## Pruned Skills` 区块重新插入准确标记。

“最近 10 条”按 transcript 行计算，包括 assistant tool-call 消息和每个 tool result，不是 10 个用户回合。

尾部用户消息是否提及某个 Skill，采用大小写不敏感的简单子字符串判断：

```python
skill_name.lower() in user_message.lower()
```

它不做语义匹配、别名识别或词边界判断，因此可能存在误匹配。

位于尾部的 `skill_view` 不会被普通 Pass 2 处理，但如果尾部严重超预算，Pass 4 可以覆盖保护并压缩它，同时留下重载标记。

相关实现见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L1066-L1106)。

## 9. Pass 3：工具调用参数结构化截断

工具调用参数本身可能很大，例如：

```json
{
  "path": "report.md",
  "content": "数万字符的文件内容"
}
```

直接按字符串切片会生成无效 JSON，使严格 Provider 返回 400，并在后续回合反复重放坏消息。

当前实现只在整个 `arguments` 超过 500 字符时尝试处理：

1. 使用 `json.loads` 解析；
2. 递归遍历 dict 和 list；
3. 保留数字、布尔值和 null；
4. 对长字符串叶子保留前 200 字符；
5. 追加专用压缩标记；
6. 用 `json.dumps(..., ensure_ascii=False)` 重新生成合法 JSON；
7. 只有最终字符串确实更短才采用。

标记类似：

```text
⟪HERMES-CONTEXT-COMPRESSION:
1,800 of 2,000 chars omitted here by Hermes's context compressor.
This is NOT part of the original tool call and must never be reproduced
in new output — always write full, untruncated content.⟫
```

### 9.1 幂等性

幂等表示：

```text
f(f(x)) = f(x)
```

第一次处理后，字符串变成“前 200 字符 + 专用标记”。下一次处理时，如果标记恰好从第 200 字符开始并位于字符串末尾，函数会直接返回原值，不再嵌套新标记或继续丢失信息。

它不会简单检查“是否包含标记”，因为新的正常工具输入可能引用旧标记。只有符合压缩器生成的精确尾部形态，才被视为已经处理。

实现见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L1482-L1540)。

## 10. Pass 3.5：历史工具图片退休

历史图片和截图可能携带巨大 Base64 数据，并受到 Provider 图片块数量或请求体大小限制。当前策略是：

- 只处理 `role=tool` 的图片；
- 保留最新 3 个带图片的工具结果消息；
- 更旧图片替换为文本占位符；
- 用户上传图片不在这一阶段退休；
- 该规则不受普通尾部边界限制。

多模态列表中的图片被替换为：

```text
[screenshot removed to save context]
```

Hermes `_multimodal` envelope 则折叠为：

```text
[screenshot removed] <text_summary 前 200 字符>
```

改写图片时还会删除过期的 `api_content` sidecar，否则 Provider 精确重放时可能重新发送已经从显示内容中移除的原始图片字节。

实现见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L1358-L1411)。

## 11. Pass 4：尾部压力降级

普通情况下，`prune_boundary` 之后的近期尾部免于 Pass 2 和 Pass 3。但如果尾部本身已经严重超出预算，Pass 4 会覆盖该保护。

尾部软上限大致为：

```text
soft_ceiling = min(1.5 × tail_token_budget, context_window × 20%)
```

并且不低于基础尾部预算。

处理顺序：

1. 首轮暂时保留最后 3 条 transcript 消息；
2. 从保护尾部较老位置开始，对工具结果摘要化、对工具参数结构化截断；
3. 每次处理后重新估算尾部 token；
4. 如果仍超预算，处理包括最后 3 条在内的其他工具内容，但暂时保留最新工具结果；
5. 如果最新工具结果单独就导致超预算，最后也可以压缩它。

“最后 3 条”按 transcript 行计算，assistant tool call 和每个 tool result 都各算一条；它只是第一轮的临时保护，不是绝对保证。

Pass 4 会覆盖近期 Skill 保护，但大 Skill 会留下 `SKILL_PRUNED` 重载标记。

实现见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L3055-L3113)。

## 12. `prune_boundary`：工具压缩保护边界

`prune_boundary` 是 Phase 1 普通工具压缩的保护尾部起点：

```text
索引 < prune_boundary   可执行普通 Pass 2/3
索引 ≥ prune_boundary   免于普通 Pass 2/3
```

在没有 token 预算时，例如 Proactive prune：

```text
prune_boundary = 消息总数 - protect_last_n
```

在完整压缩中，会从最新消息向前累加 token，找到能够容纳在尾部预算内的区域。消息数量只提供最多 8 条的参考底座，token 预算优先。

需要强调，`prune_boundary` 之后并不是绝对不动：

- Pass 1 去重覆盖整个 transcript；
- Pass 3.5 图片退休覆盖整个 transcript 的工具图片；
- Pass 4 可以在压力下处理保护尾部；
- 后续 Lean 尾部降级还可能继续改写旧工具结果。

## 13. `compress_end`：LLM 摘要尾部边界

工具压缩完成后，Hermes 重新计算：

```text
messages[:compress_start]              保留头部
messages[compress_start:compress_end]  交给 LLM 摘要
messages[compress_end:]                最终保留尾部
```

默认 Lean 模式的基础尾部预算为：

```text
B = clamp(context_window × 2.5%, 10K, 25K)
B = min(B, context_window × 20%)
```

软上限通常为：

```text
S = min(1.5 × B, context_window × 20%)
```

计算步骤如下：

1. 确定永久保留头部；第一次压缩通常包括 system 和 `protect_first_n=3`，后续 `protect_first_n` 衰减为 0。
2. 从最新消息向前累加估算 token，尽量装入软上限 `S`。
3. 如果整个会话都能装入 `S`，改用更严格的基础预算 `B` 重新切分，确保摘要确实取得进展。
4. 调整边界，避免切断 assistant tool call 与连续 tool results。
5. 通常保证最新真实用户消息位于尾部。
6. 必要时允许从一个超大的活跃工具回合中间切开。
7. 如果未触发超大回合例外，保证最近可见 assistant 回复位于尾部。
8. 按 `min_tail_user_messages` 保留至少 N 个真实用户消息。
9. 最终再次校正工具组，并确保摘要中段非空。

消息 token 估算不仅计算 `content`，还包括 `api_content`、完整 `tool_calls`、Provider 必须重放的 reasoning/message items、结构开销和多模态内容。

实现见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L4795-L4890)。

## 14. 两个尾部边界是否一致

不一致。它们使用相似预算，但分别计算：

```text
P = prune_boundary
E = compress_end
```

### 当 `P < E`

```text
[0, P)   工具先压缩，随后进入 LLM 摘要
[P, E)   未经过普通工具 Pass 2，但仍进入 LLM 摘要
[E, end) 最终保留尾部
```

此时工具阶段保护的部分内容，最终仍会被会话摘要替换。

### 当 `E < P`

```text
[0, E)   工具先压缩，随后进入 LLM 摘要
[E, P)   已经被工具压缩，但最终作为尾部保留
[P, end) 普通工具压缩和 LLM 摘要均保护
```

此时一部分最终保留尾部只能看到工具 stub，而不是原始工具结果。

两者不共用边界的原因是：工具压缩只改写单条消息内容，不删除 call/result 行；会话摘要会用一条综合摘要替换整个中段，因此必须额外维护用户任务、assistant 回复、工具组和 role 合法性。

但这种设计也确实导致工具压缩与摘要不是全局联合优化。

## 15. Lean 模式的尾部工具降级

正式计算出 `compress_end` 后，Lean 模式还会检查最终尾部：

```python
_demote_stale_tail_tools(messages, compress_end)
```

规则是：

- 相邻 tool result 视为一个并行工具轮次；
- 保留最新 6 个工具轮次；
- 更老的字符串工具结果如果至少 1,500 字符，替换成恢复 stub；
- 已包含 `SKILL_PRUNED` 的行和已有摘要 stub 不处理。

恢复 stub 类似：

```text
[terminal output demoted at compaction — 18,542 chars preserved in
session history. Recover with session_search(query=...,
session_id='...')]
```

因此最终摘要尾部也不保证全部原样保留，只是免于 LLM 会话摘要。

实现见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L3476-L3502)。

## 16. Proactive prune

Proactive prune 是在完整上下文压缩之前，提前只做确定性工具清理的路径。

```text
普通完整压缩：工具压缩 → LLM 会话摘要 → 重组上下文
Proactive prune：工具压缩 → 判断收益 → 直接提交
```

默认关闭：

```yaml
proactive_prune_tokens: 0
```

开启后，它可以在大上下文模型尚未达到完整压缩阈值时，提前减少每次请求重复携带的终端、网页和文件输出。

默认还要求：

```yaml
proactive_prune_min_result_chars: 8000
proactive_prune_min_reclaim_tokens: 4096
```

只有预计至少回收 4,096 token 才会提交，否则丢弃准备结果，继续使用原始消息。这是为了避免只节省少量 token，却破坏整个 Prompt Cache 前缀。

成功后还会设置 regrowth runway，只有上下文重新增长足够多，才允许下一次 Proactive prune。

实现见 [`context_compressor.py`](https://github.com/NousResearch/hermes-agent/blob/be59f0411e8fffa1e6f48425f7885c5c6badb705/agent/context_compressor.py#L3219-L3288)。

## 17. 当前方案的主要矛盾

### 17.1 语义判断发生得太晚

工具结果先被固定规则压成 stub，摘要 LLM 无法判断原始内容中哪些错误、证据或结论值得保留。

### 17.2 两套边界局部最优

`prune_boundary` 和 `compress_end` 分别解决局部问题，可能出现“工具阶段保护但摘要阶段删除”或“工具阶段压缩但摘要阶段保留”的交叉状态。

### 17.3 没有达到目标即停止

所有 Pass 依次执行。即使去重后已经获得足够安全余量，仍可能继续执行更有损的工具摘要，并随后做完整 LLM 会话摘要。

### 17.4 双重有损

```text
原始工具输出
→ 一行工具 stub
→ LLM 会话摘要
```

每层只能在上一层剩余信息上继续概括，结果越来越抽象。

### 17.5 恢复指针不一致

Lean 尾部 stub 包含 `session_search` 提示，但普通 Pass 2 和 Duplicate 占位符通常没有精确 `message_id`、`tool_call_id` 或恢复命令。

### 17.6 用户决策仍按工具日志处理

`clarify` 回答虽然受到特殊保护，但本质仍是 tool result，并受到 199 字符上限，而不是作为高优先级用户决策持久保存。

## 18. 建议的联合优化方案

### 18.1 建立统一 Retention Plan

先扫描历史，不立即改写，为每个完整消息组记录：

```text
message_id
tool_call_id
工具类型
原始 token 数
是否包含错误、路径或用户决策
是否重复
是否属于当前任务
是否可从数据库恢复
完整工具调用组范围
```

然后一次性决定：

```text
永久保留头部
需要摘要的历史中段
需要保留的近期尾部
每个工具结果允许占用的证据预算
```

### 18.2 分级压缩并在达到目标后停止

```text
Level 0：无损或近似无损
  - 全文确认后的重复去重
  - 精确恢复指针
  - 删除过期 sidecar
  - 图片外置或引用化

重新估算；达到安全余量即停止

Level 1：低损压缩
  - 合法 JSON 参数截断
  - 重复日志折叠
  - 工具专用证据提取

重新估算；达到安全余量即停止

Level 2：历史中段 LLM 摘要
  - 使用结构化工具证据而非极简 stub

重新估算；达到安全余量即停止

Level 3：尾部压力降级
  - 只在仍无法满足窗口时处理近期工具内容
```

### 18.3 用证据型 Tool Digest 替代统计型 Stub

当前：

```text
[terminal] pytest -> exit 1, 420 lines
```

建议：

```text
Tool: terminal
Call: pytest tests/db
Outcome: exit 1
Key evidence:
- DatabaseError: lock timeout
- pool usage 100/100
- db.py:173
Original size: 31,402 chars
Recovery: session=abc, message_id=782, tool_call_id=c17
```

LLM 可以据此生成有意义的会话摘要，而不必读取全部 31K 原文。

### 18.4 将用户决策提升为一等信息

有效 `clarify` 回答应转化为独立结构：

```text
UserDecision {
  question_id,
  answer,
  source_message_id,
  timestamp
}
```

每个问题至少保留一个完整选择，多选保留所有选项，自由文本再单独限长，并提供恢复指针。

### 18.5 统一总预算

先计算：

```text
可用消息预算
= context_window
- max_output_tokens
- system_prompt
- tool_schemas
- provider_overhead
```

再按信息价值分配：

```text
当前用户任务与用户决策    最高优先级
当前工具回合              高优先级
关键错误和执行证据        高优先级
历史会话摘要              中高优先级
历史工具证据              动态分配
重复日志                  最低优先级
```

这样工具压缩和会话摘要共享同一份预算和同一个边界计划，而不是分别做局部决策。

## 19. 结论

Hermes 当前的工具压缩不是简单的日志截断器，而是一套用于保证 Provider 协议合法、降低重复请求成本、维持会话可运行性的确定性状态压缩机制。它在以下方面设计较成熟：

- 保持工具参数 JSON 合法；
- 避免工具调用和结果丢失配对；
- 保护近期 Skill 并提供重载标记；
- 退休历史图片并清除过期 replay sidecar；
- 通过收益门槛和 regrowth runway 控制 Prompt Cache 成本；
- 在压力情况下保证会话仍可装入上下文窗口。

但它的核心局限同样明确：

```text
工具压缩先做有损决策
→ LLM 摘要只能看到剩余信息
→ 两套边界又分别计算
```

因此当前方案更擅长“保证继续运行”，而不是“最大化单位 token 的信息价值”。更理想的方向是建立统一 Retention Plan，以完整工具组为单位分配预算，用证据型 Tool Digest 连接确定性压缩和 LLM 摘要，并在每一级压缩后重新估算、达到目标即停止。
