# 大型工具结果管理：外置保存、检索与上下文控制

本文定义 `my-agent` 处理大型工具结果的目标设计。这里的“大型工具结果”包括：

- 命令执行产生的构建日志、测试日志和运行日志；
- 文件读取返回的长文本、PDF 或 Notebook；
- 代码搜索、文件搜索和网页抓取结果；
- MCP 或其他外部工具返回的大型 JSON、表格和文本；
- 任何不适合完整放入一次模型上下文的结果。

如果只记一句话，请记住：

> 原始证据不做不可逆压缩；完整结果保存在上下文之外，模型通过预览、检索和范围读取逐步获得证据，只在会话过长时压缩已经形成的工作状态。

## 1. 问题是什么

最简单的 Agent 会把工具结果直接追加到对话：

```text
模型调用工具
→ 工具返回结果
→ 将完整结果加入下一次模型请求
```

当工具只返回几十行时，这种方式没有问题。但一次测试可能产生数 MB 日志，一次搜索可能命中数千个文件，一次数据库查询可能返回数十万行。如果完整加入上下文，会导致：

- 单个结果立即消耗大量 token；
- 后续每一轮都重复携带同一份结果；
- 无关内容干扰模型注意力；
- 会话提前触发 Compact；
- 请求超过模型上下文或 API 请求体限制；
- 成本、延迟和失败概率增加。

一个直观方案是对工具结果生成摘要，但把摘要当作原文替代品会引入新的问题：

- 摘要可能漏掉尚未意识到的重要信息；
- 数字、错误码、路径和标识符可能被写错；
- 不同结果类型需要不同的摘要策略；
- 摘要生成增加一次模型调用、延迟和费用；
- 后续调查方向改变后，原摘要可能不再适用；
- 如果没有原文引用，结论无法核验。

因此，本项目默认不对单个大型工具结果做不可逆语义摘要。

## 2. 设计范围

本文解决三个不同问题中的第一个，并说明它们之间的边界：

| 问题 | 默认策略 |
|---|---|
| 单次工具结果太大 | 外置保存、确定性预览、检索和范围读取 |
| 整个会话历史太长 | 清理旧工具结果，必要时压缩任务工作状态 |
| 模型最终回答太长 | 提高单轮输出额度或在后续轮次继续生成 |

这三类限制不能用同一个“摘要”功能处理。

## 3. 设计原则

### 3.1 原文是事实源

工具完成后，系统首先保存未经语义改写的原始结果：

```text
artifact://runs/<run-id>/tool-results/<call-id>
```

预览、搜索结果、统计信息和模型结论都是原文的派生视图。派生视图可以重建，原文不能被它们替代。

### 3.2 截断必须显式

任何不完整结果都必须告诉模型：

- `truncated=true`；
- 原始结果总大小；
- 当前展示的范围；
- 完整结果引用；
- 可用的继续读取操作。

不能只返回结果开头而不说明已截断。否则模型可能把“预览中没有发现”误判为“完整结果中不存在”。

### 3.3 检索优先于顺序翻页

模型调查大型结果时，推荐顺序是：

```text
过滤 → 计数 → 搜索 → 读取命中附近 → 必要时分页
```

分页保证完整可访问，检索保证效率。模型不应逐页阅读数 MB 日志，正如人类通常会先搜索错误码、请求 ID 或关键字。

### 3.4 继续读取同一个快照

模型需要更多内容时，必须读取已保存的工具结果，不能重新执行原工具。

重新执行可能：

- 产生副作用；
- 得到不同时间点的数据；
- 重复消耗费用；
- 让前后证据来自不同快照；
- 使问题难以复现，调查结论由随机性决定。

### 3.5 工具使用通用读取协议

不同工具可以有不同的首次预览策略，但溢出后尽量统一成少量通用操作：

```text
artifact.stat
artifact.head
artifact.tail
artifact.read_range
artifact.search
artifact.count
```

这样无需为每种工具开发一套 LLM 摘要器。

## 4. 总体架构

```text
                    ┌──────────────────────┐
                    │      Tool Runner     │
                    └──────────┬───────────┘
                               │ 原始结果流
                               ▼
                    ┌──────────────────────┐
                    │    Artifact Store    │
                    │ 完整保存、生成稳定引用 │
                    └──────────┬───────────┘
                               │ 元数据
                               ▼
                    ┌──────────────────────┐
                    │ Result Policy Engine │
                    │ 大小、类型、状态判断   │
                    └──────┬────────┬──────┘
                           │        │
                       小结果        大结果
                           │        │
                           ▼        ▼
                       完整内联    Preview Builder
                                      │
                                      ▼
                              ref + preview + 状态
                                      │
                                      ▼
                                    Model
                                      │
                         search/count/read_range
                                      │
                                      ▼
                              Artifact Reader
```

### 4.1 Artifact Store

Artifact Store 负责：

- 流式接收工具输出，避免全部驻留内存；
- 保存 stdout、stderr、结构化内容和附件；
- 计算字节数、行数、哈希和内容类型；
- 生成在当前运行中稳定的 `result_ref`；
- 支持按字节或行范围读取；
- 支持文本搜索；
- 执行访问控制、过期和清理策略。

建议原文可以按以下方式组织：

```text
run-data/
└── <run-id>/
    └── tool-results/
        └── <call-id>/
            ├── raw.stdout
            ├── raw.stderr
            ├── structured.json
            └── metadata.json
```

### 4.2 Result Policy Engine

策略引擎根据以下信息选择返回方式：

```text
工具类型
+ 内容类型
+ 结果大小
+ 成功或失败状态
+ 当前上下文剩余预算
+ 工具是否提供原生分页
```

第一版不需要复杂评分模型，可以使用确定性规则：

```python
if result.inline_tokens <= inline_budget:
    return inline(result)

persist(result)

if result.status == "failed":
    return head_tail_preview(result)

return head_preview(result)
```

## 5. 统一结果信封

模型收到的结果使用统一信封：

```json
{
  "call_id": "call_017",
  "tool": "run_command",
  "status": "failed",
  "content_type": "text/x-log",
  "truncated": true,
  "result_ref": "artifact://runs/run_123/tool-results/call_017",
  "total_bytes": 8349120,
  "total_lines": 184223,
  "sha256": "...",
  "visible_ranges": [
    {"start_line": 1, "end_line": 100},
    {"start_line": 184124, "end_line": 184223}
  ],
  "preview": "...",
  "available_operations": [
    "stat",
    "search",
    "count",
    "read_range",
    "head",
    "tail"
  ],
  "guidance": "The preview is incomplete. Search or read the stored result before concluding that information is absent."
}
```

字段语义：

- `status` 是工具调用状态，不是内容质量判断；
- `truncated` 表示模型当前看到的内容是否完整；
- `result_ref` 指向这次调用产生的不可变快照；
- `visible_ranges` 明确模型已经看到哪些部分；
- `total_lines` 无法准确计算时可以省略或标记为下界；
- `available_operations` 只列出当前结果实际支持的操作；
- `guidance` 防止模型把预览误认为全文。

## 6. 通用 Artifact 操作

### 6.1 `artifact.stat`

用于了解结果规模和能力：

```json
{
  "ref": "artifact://runs/run_123/tool-results/call_017"
}
```

返回：

```json
{
  "content_type": "text/x-log",
  "total_bytes": 8349120,
  "total_lines": 184223,
  "searchable": true,
  "range_unit": "line"
}
```

### 6.2 `artifact.search`

```json
{
  "ref": "artifact://runs/run_123/tool-results/call_017",
  "query": "ERROR|Exception|timeout",
  "offset": 0,
  "limit": 100,
  "context_before": 3,
  "context_after": 10,
  "case_sensitive": false
}
```

返回：

```json
{
  "total_matches": 347,
  "returned_matches": 100,
  "offset": 0,
  "next_offset": 100,
  "has_more": true,
  "matches": [
    {
      "start_line": 182940,
      "end_line": 182972,
      "text": "..."
    }
  ]
}
```

### 6.3 `artifact.read_range`

```json
{
  "ref": "artifact://runs/run_123/tool-results/call_017",
  "start_line": 182900,
  "line_count": 200
}
```

每次读取仍然必须受最大 token、字符数或行数限制。请求过大时返回可操作错误：

```json
{
  "error": "requested_range_too_large",
  "maximum_line_count": 1000,
  "suggestion": "Use search or request a smaller range."
}
```

### 6.4 `artifact.count`

```json
{
  "ref": "artifact://runs/run_123/tool-results/call_017",
  "query": "PoolTimeout",
  "case_sensitive": true
}
```

返回：

```json
{
  "count": 47,
  "count_is_complete": true
}
```

`count_is_complete=false` 时必须明确表示当前结果只是下界。

## 7. 不同工具的首次返回策略

本项目只为“首次展示形式”做轻量适配，不为每种类型生成语义摘要。

| 工具结果 | 小结果 | 大结果 | 继续读取方式 |
|---|---|---|---|
| 文件读取 | 全文 | 第一段 + 总行数 + ref | `read_range` |
| PDF | 全文或少量页面 | 页范围 + 总页数 + ref | `read_pages` |
| 文件名搜索 | 全部文件 | 前 N 条 + 总数/下界 | 缩小路径或模式 |
| 内容搜索 | 全部命中 | 前 N 条 + `next_offset` | `offset + limit` |
| 成功命令 | 全部输出 | head + ref | `search/read_range` |
| 失败命令 | 全部输出 | head + tail + ref | `search/read_range` |
| 表格/JSON | 全部内容 | schema + 前 N 行/项 + ref | filter/query/range |
| MCP | 按工具协议 | ref + 通用预览 | 原生分页或 Artifact 操作 |

### 7.1 文件读取

文件读取采用行范围：

```json
{
  "path": "/project/src/session.py",
  "offset": 700,
  "limit": 200
}
```

首次未指定范围时，从开头读取到单次预算。响应必须包含总行数和下一次建议的 `offset`。

### 7.2 文件名搜索

文件名搜索达到数量限制后，优先要求模型缩小：

```text
path
glob pattern
文件扩展名
子目录
```

文件名搜索不一定需要翻页。对于代码任务，缩小搜索空间通常比获取第 101 到 200 个结果更有效。

### 7.3 内容搜索

内容搜索提供三种模式：

```text
files_with_matches  只返回文件名
content             返回匹配行和附近上下文
count               只返回每个文件或全部范围的匹配数
```

模型推荐先使用 `files_with_matches` 或 `count`，再对少量目标使用 `content`。

### 7.4 命令输出

命令运行过程中，stdout 和 stderr 应持续写入 Artifact Store。命令结束后，再决定内联多少内容。

失败结果默认提供 head 和 tail，因为：

- 开头通常包含命令、环境和配置；
- 结尾通常包含异常、测试汇总和退出原因。

即使失败，也必须保留可读取的 `result_ref`，不能只留下不可恢复的头尾摘录。

### 7.5 MCP 结果

优先使用 MCP 工具自己提供的：

```text
cursor
offset
limit
has_more
next_cursor
过滤和排序参数
```

如果 MCP 工具不支持分页并返回巨大文本，则由 Agent Runtime 完整落盘，转换为统一 Artifact 协议。

## 8. 模型侧使用约定

系统提示应告诉模型：

```text
Tool results may be truncated.

When truncated=true:
1. Do not treat the preview as the complete result.
2. Search the stored result before reading large sequential ranges.
3. Use count when you need prevalence rather than examples.
4. Read the surrounding range of important matches.
5. Do not rerun the original tool solely to recover omitted output.
6. Cite the result_ref and source range when conclusions depend on the artifact.
7. Stop retrieving when the available evidence is sufficient for the task.
```

模型不应因为 `has_more=true` 就无条件读取所有后续页面。是否继续取决于当前任务是否仍缺少证据。

## 9. 完整示例：调查测试超时

用户要求：

```text
排查 refreshSession 集成测试为什么超时。
```

### 9.1 执行测试

测试生成 8.3 MB 日志并失败。Runtime 保存完整结果，返回：

```json
{
  "status": "failed",
  "truncated": true,
  "result_ref": "artifact://runs/run_123/tool-results/test_01",
  "total_lines": 184223,
  "visible_ranges": [
    {"start_line": 1, "end_line": 100},
    {"start_line": 184124, "end_line": 184223}
  ],
  "preview": "<head>\n...\n<tail>\nPoolTimeout..."
}
```

### 9.2 模型先计数

```json
{
  "ref": "artifact://runs/run_123/tool-results/test_01",
  "query": "PoolTimeout"
}
```

返回 `count=47`。

### 9.3 搜索首次发生位置

```json
{
  "ref": "artifact://runs/run_123/tool-results/test_01",
  "query": "PoolTimeout",
  "offset": 0,
  "limit": 5,
  "context_before": 10,
  "context_after": 20
}
```

模型发现第一次异常附近包含：

```text
pool_size=10 checked_out=10 idle=0 waiting=7
```

### 9.4 关联请求

模型从命中内容中获得 `request_id=ab18`，继续搜索：

```json
{
  "ref": "artifact://runs/run_123/tool-results/test_01",
  "query": "request_id=ab18",
  "offset": 0,
  "limit": 100
}
```

然后读取最关键命中附近的完整范围。模型最终可以表达：

```text
已确认：异常发生时连接池 10 个连接全部处于 checked_out 状态。
待确认：可能存在未释放事务，需要检查 refreshSession 的异常返回路径。
```

整个过程中，模型没有读取 8.3 MB 全文，也没有依赖可能遗漏信息的自动摘要。

## 10. 与会话 Compact 的关系

大型工具结果管理不能完全取代会话 Compact。

即使每个工具结果只进入少量内容，长时间运行后仍会积累：

- 用户要求；
- 模型分析；
- 多次检索结果；
- 修改记录；
- 测试结论；
- 失败尝试和决策。

当会话接近上下文上限时，应按以下顺序处理：

```text
1. 移除已经完成使命的旧工具预览
2. 保留对应 result_ref 和最终结论
3. 保留最近对话原文
4. 仍然过大时，对任务工作状态执行 Compact
```

Compact 摘要应保留：

- 用户目标和明确/不要的内容；
- 已做决策及其原因；
- 已修改文件；
- 已运行命令和最终结果；
- 已确认事实及 Artifact 引用；
- 失败尝试；
- 当前状态；
- 未解决问题和下一步。

它不需要保存已经外置的完整工具内容。

因此，系统压缩的是：

```text
模型从证据中建立的工作状态
```

而不是：

```text
原始证据本身
```

## 11. 安全与生命周期

工具结果可能包含：

- Access Token、Cookie 和密码；
- 私钥和连接字符串；
- 用户个人数据；
- 内部源码、日志和数据库记录。

Artifact Store 必须：

- 继承原工具调用的访问权限；
- 不允许其他运行通过猜测引用读取；
- 对日志和错误信息中的引用进行脱敏；
- 设置保留时间和清理策略；
- 记录读取审计；
- 对静态数据按部署要求加密；
- 删除运行时同时删除其 Artifact，或明确声明独立保留策略。

预览也需要脱敏。不能因为原文保存在本机，就默认允许把敏感字段发送给模型。

## 12. 监控指标

至少记录：

```text
tool_result_total_bytes
tool_result_inline_bytes
tool_result_spilled_total
artifact_search_total
artifact_read_range_total
artifact_tokens_returned
artifact_repeated_query_total
artifact_expired_read_total
context_tokens_avoided
```

质量指标包括：

- 模型是否把截断预览误认为全文；
- 模型是否能够通过检索找到关键证据；
- 模型平均需要多少次检索；
- 是否出现重复执行原工具以恢复输出；
- 引用的范围是否真的支持最终结论；
- 结果外置后任务成功率是否下降。

## 13. 分阶段实现建议

### 阶段一：基础外置

- 大结果完整落盘；
- 返回 `result_ref`、总大小和 `truncated`；
- 提供 `head`、`tail`、`read_range`；
- 成功和失败结果都保留可恢复引用。

### 阶段二：通用检索

- 增加 `search` 和 `count`；
- 增加 `offset`、`limit`、`has_more`；
- 返回稳定行号；
- 对重复查询和累计读取做预算控制。

### 阶段三：工具专属首次视图

- 文件读取返回第一页；
- 搜索支持 `files_with_matches/content/count`；
- 失败日志使用 head + tail；
- 表格返回 schema、行数和少量样本；
- JSON 返回顶层结构和可查询路径。

### 阶段四：会话生命周期管理

- 旧工具预览优先逐出上下文；
- 保留 `result_ref` 和已确认结论；
- 增加会话 Compact；
- Compact 后验证引用仍然可访问。

只有高准确性领域确实需要时，才进一步增加针对特定结果类型的确定性事实提取和摘要校验。它应作为可选增强层，而不是大型结果管理的必要前提。

## 14. 与 Claude Code 的对应关系

Claude Code 当前公开行为可以作为这一设计的参考：

- Read 对大文件返回 `PARTIAL view`，使用 `offset` 和 `limit` 继续；
- PDF 使用 `pages` 范围，一次限制页数；
- Grep 提供 `files_with_matches`、`content` 和 `count` 模式，并支持
  `offset` 和 `head_limit`；
- Glob 最多返回一定数量的文件，达到上限后要求缩小模式；
- 大型成功命令输出保存到会话文件，并给模型路径和短预览；
- MCP 大结果超过限制后写入会话 `tool-results` 目录，并用文件引用替换；
- 当整个上下文接近上限时，先清旧工具结果，再压缩会话。

需要注意，本项目不必完全复制 Claude Code 的细节。例如 Claude Code 当前对超长失败命令输出主要返回头尾摘录，而本项目设计要求成功和失败结果都保留稳定 `result_ref`，以提高可恢复性。

参考资料：

- [Claude Code 工具参考](https://code.claude.com/docs/zh-CN/tools-reference)
- [Claude Code MCP 输出限制](https://code.claude.com/docs/en/mcp)
- [Claude Code 上下文管理](https://code.claude.com/docs/en/how-claude-code-works)
