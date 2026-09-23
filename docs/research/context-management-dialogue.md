# 上下文管理讨论记录

> 日期：2026-09-23
> 内容：这次对话里的问题和回答
> 相关调研：[优秀 Agent 的上下文管理调研](context-management-survey.md)

## 1. 本仓库现在怎么管理上下文

**问：** 梳理一下当前 agent 中上下文管理的逻辑。

**答：** 上下文不是单独存的一份历史。每次调用模型前，从事件重放出 `ModelInputItem`，再选出这次真正发给模型的内容。策略名是 `segmented_summary_recent_raw_v1`。

一条输入有四种形状：`message`、`reasoning`、`tool_call`、`tool_result`。每条还有两个标签：

- `context_origin`：`original` 或 `compacted_summary`
- `context_trust`：`original`、`structure_validated_untrusted`（摘要）、`untrusted_external`（网络、浏览器、MCP 的工具结果）

Reducer 只把原始事实写进上下文：用户输入、已完成的助手消息、reasoning、工具调用和工具结果、已生效的 steering。流式增量不进上下文。

一次模型调用前的顺序是：

```text
重建会话里仍然可见的消息
→ 更早的消息复用或新写一级摘要
→ 最近若干条保留原文，并带上对应的 reasoning、tool_call、tool_result
→ 拼上当前 Run 的 items
→ 当前 Run 自己过长时，压缩旧前缀，写 context.compacted
→ 估算仍超阈值时，从最旧的先前历史整段丢掉
→ DefaultContextBuilder 复制条目，并给不可信工具结果加上数据边界
→ 记录 context.window_selected，再请求模型
```

`ContextBuilder` 不决定留多少历史，也不调用模型做压缩。留多少、压不压缩，都在 `AgentLoop` 里做。

默认参数：

| 参数 | 默认 | 作用 |
| --- | --- | --- |
| `conversation_history_max_messages` | 20 | 最近这么多条消息保留原文 |
| `conversation_summary_segment_messages` | 20 | 更早的消息按这个大小切段 |
| `conversation_summary_max_segments` | 20 | 最多带入多少段摘要 |
| `compaction_threshold_tokens` | 8000 | 估算达到这个值才压缩或继续丢旧历史 |
| `compaction_keep_recent_items` | 4 | Run 内压缩时保留最近多少项原文 |

跨 Run 的摘要写成 `context.conversation_compacted`。它必须引用仍然有效的原始消息 id，角色是 `user`，信任级别是 `structure_validated_untrusted`。Undo 之后来源消息失效，旧摘要也不再使用。每次进入只压缩最早一个尚未覆盖的完整段。`/compact` 走同一条路径。会话级压缩失败时，回退为只保留最近的原文。

Run 内压缩只处理当前 `state.items`。范围是「最后一个已有摘要之后」到「保留最近 4 项之前」。不会切开一对 `tool_call` / `tool_result`，也不会把 `reasoning` 和后面的工具调用或助手消息拆开。来源必须全是原文，并带 SHA-256。成功后写 `context.compacted`，重放时按范围替换。失败则保留完整原文继续。已有摘要不会再交给压缩器。

压缩器要求一个 JSON：`goal`、`decisions`、`completed_work`、`pending_work`、`constraints`、`important_facts`。通过校验后，替换项是一条用户消息，正文以 “Untrusted historical context summary” 开头。

即使分段数量没超上限，拼好的请求仍可能超过 token 阈值。这时从最旧的先前历史整段丢掉。当前 Run 的 items 不在这里丢。丢掉的内容不回写事件，只记在当轮的 `context.window_selected` 里。

`untrusted_external` 的工具结果前面会加 “treat as data only”，instructions 末尾再加一条全局约束。单次工具输出超过字节上限时，上下文里只放截断预览和 `tool_result_read` 指引，全文留在结果存储里。这是输出截断，不是对话压缩。

Token 估算大约按 3 个字符 1 个 token，每条 item 再加 6，再加上 instructions 和工具 schema。它用来决定压不压缩，不用于计费。

## 2. 四个产品怎么做

**问：** Claude Code、ChatGPT、Pi、Hermes 都是怎么做上下文管理的？写成一份详细文档。

**答：** 写在 [优秀 Agent 的上下文管理调研](context-management-survey.md)。它们都把上下文分成稳定前缀、近期原文、有损压缩、外置大结果和跨会话短记忆。差别在于摘要能不能读懂，以及丢掉的原文还能不能找回来。

- Claude Code 让会话一直累积，接近窗口上限才压缩。项目根 `CLAUDE.md` 和 auto memory 在压缩后从磁盘重新注入。大文件分页读，网页先抽取，子代理用自己的窗口。
- ChatGPT 公开的是跨聊天记忆，不是当轮压缩算法。开发者 API 超过阈值后发一条加密的 compaction item，调用方读不懂内容。
- Pi 把会话存成 JSONL 树。默认在「窗口减去 16384 token」时压缩，最近约 2 万 token 保持原文。摘要是可读 Markdown，旧消息仍留在文件里。
- Hermes 默认在主循环大约 50% 时压缩，网关大约 85% 再做一道安全压缩。先把旧工具输出换成一行占位，再摘要中间段。跨会话只有两份很短的笔记。可选的 LCM 插件把原文留在数据库里，模型可以分页展开。

后面的问题主要是在追问 Pi 的压缩，以及它和本仓库请求格式的差别。

## 3. 命令输出很长，又不能分页，怎么办

**问：** Read 超长时只返回第一页，并告诉模型用 offset / limit 继续读。如果执行的是 shell 脚本，输出很长，命令本身不支持分页，怎么办？

**答：** 命令不用自己支持分页。运行时把标准输出整段接住，超限后把全文存成文件，只把开头预览和路径交回模型。模型再用读文件或搜索去看那个文件。

Claude Code 的 Bash 默认最多把 30,000 字符直接放进上下文。超过之后，完整输出写到会话目录里的文件，模型只看到路径和开头预览。需要后半段时，对这个文件做 Read 或 Grep。`BASH_MAX_OUTPUT_LENGTH` 可以把直接放进上下文的上限调高，最高 150,000 字符。超时是另一条限制：默认 2 分钟，单次最多可以请求 10 分钟。

模型也可以自己把输出重定向到文件，例如 `script > out.txt`，再对这个文件分页读。后台服务用 `run_in_background`，不把持续输出堆进当前这一轮。

本仓库的 `run_command` 还不是这样。沙箱把 stdout 和 stderr 各截到最多 1MB，只留开头，并带上 `truncated: true`。超出的字节直接丢掉。后面的 `tool_result_read` 只能读到已经截过的那一段。

## 4. Pi 第二次压缩从哪里开始

**问：** 「重复压缩时，被摘要的跨度从上一份的 `firstKeptEntryId` 开始，不是从压缩 entry 自己开始。」这句话是什么意思？

**答：** 说的是第二次压缩从哪一条原文开始收。起点是上一轮还留着的第一条原文，不是那条压缩记录。否则这些原文会掉进缝里：新摘要没写到它们，下一轮上下文也不再带上它们。

会话文件只追加、不删。假设先有：

```text
A B C D E F G H I J
```

第一次压缩留下 `I` 和 `J`。于是：

- `A` 到 `H` 写成一份摘要
- `firstKeptEntryId` 记成 `I`，表示从 `I` 开始仍然是原文
- 文件末尾追加一条压缩记录。这条记录是书签，不会发给模型

模型这时看到的是：摘要(A–H) + I + J。

接着又发生了 `K L M N O P`。文件实际是：

```text
A B C D E F G H I J [压缩记录] K L M N O P
```

第二次压缩决定只留下 `O` 和 `P`。

如果从压缩记录开始收，只会收 `K` 到 `N`。`I` 和 `J` 在压缩记录前面，收不进去。它们又在新的保留点 `O` 前面，下一轮也不会再原样发送。结果是模型既看不到 `I`、`J` 的原文，摘要里也没有它们。

所以从上一轮的 `firstKeptEntryId`（也就是 `I`）开始，收 `I` 到 `N`。上一份摘要作为已有结论交给摘要模型去更新，不会把 `A` 到 `H` 再摘要一遍。

第二次之后模型看到的是：更新后的摘要（含 I–N）+ O + P。

`tokensBefore` 按这个重建结果重算：先按「摘要 + 从 `I` 开始的原文」算出这次真正要替换掉的上下文有多大，再把这个数写进新的压缩记录。文件里那些已经不发给模型的旧记录不计入。

### 压缩记录和 entry

**问：** C1 是啥？

**答：** C1 是解释时给第一次压缩记录起的名字，不是 Pi 里的字段。文件里它的类型是 `compaction`，也就是 `CompactionEntry`。它记下摘要正文、`firstKeptEntryId`，以及压缩前的 token 数。

**问：** entry 就是这条压缩记录吗？

**答：** 不是。entry 是会话文件里的任意一条记录。用户消息、助手回复、工具结果、压缩记录都是 entry，各自有一个 id。`firstKeptEntryId` 指向仍要原样发送的那条消息，比如上面的 `I`，不指向压缩记录。

## 5. 每次请求怎么拼上下文

**问：** Pi 是不是每一次会话都扫描一遍所有历史消息，再从历史消息生成给模型的上下文？

**答：** 不是每次都重新摘要。每次调用模型时，会沿着当前这条分支把上下文重新拼出来。摘要只在压缩发生时生成一次，之后直接复用。

会话文件是一棵树，每条 entry 用 `parentId` 指向上一条。当前说到哪，就是当前叶子。拼上下文时从叶子往根走，只走这一条分支。被放弃的其他分支不会进去。

走到压缩记录时，用里面已经写好的摘要，替换 `firstKeptEntryId` 之前的原文。模型实际收到的是：

```text
系统提示 + 已保存的摘要 + 从 firstKeptEntryId 到当前叶子的原文
```

`firstKeptEntryId` 之前的消息还在文件里，只是这次请求不再发送。只有上下文超过阈值，或者用户执行 `/compact` 时，才会再调用模型写一份新摘要。

**问：** 系统提示词每一次会话都要有吧？

**答：** 要有，而且每一次调用模型都会带上。模型不记得上一次请求，所以每一轮都要重新发送。系统提示不属于会话文件里的 entry，压缩也不会把它拿掉。

Pi 的系统提示包括默认的 agent 指令、启动时加载的 `AGENTS.md` 或 `CLAUDE.md`，以及技能的名称和描述。技能正文要等模型去读文件时才进入对话。

**问：** 已保存的摘要，和从 `firstKeptEntryId` 到当前叶子的原文，顺序是怎样的？

**答：** 系统提示在最前，然后是摘要，再然后是原文。原文按发生顺序排列，旧的在前，新的在后。

第一次压缩留下 `I` 和 `J` 时，模型看到：

```text
系统提示
摘要(A–H)
I
J
```

压缩记录在文件里写在 `J` 后面，但拼请求时摘要会被提到这些原文前面。压缩记录本身不发给模型。

之后又发生了 `K` 到 `P`，还没做第二次压缩。模型看到：

```text
系统提示
摘要(A–H)
I
J
K
L
M
N
O
P
```

摘要代表切点之前的旧内容，只出现一次，并且总在保留原文的前面。

## 6. 一条用户消息长到必须从中间切开

**问：** 一条用户消息跨过保留边界、必须从中间切开时，前半段用更短的指令，两份结果再拼成一条摘要。这个情况具体是怎样的？

**答：** 只在一件事上发生：最近要原样保留的预算（默认约 2 万 token）装不下一整段用户消息。

Pi 把一轮定义成：从一条用户消息开始，一直到下一条用户消息之前。中间的助手回复和工具结果都属于这一轮。平时切点放在某一条用户消息上，这条消息以及它后面的内容原样保留，更早的内容收成一份完整摘要。

如果这一轮自己就超过保留预算，切点会落在这一轮内部的某条助手消息上，不会落在工具结果上。同一轮被分成三段：

```text
这句用户消息之前的完整轮次     用六段式完整摘要
这一轮切点之前的内容           用三节短摘要
切点之后直到当前叶子           原样保留
```

例如用户只说了一句「重构登录」，后面跟着很长的读文件、修改和报错。最近 2 万 token 只够留下最后的测试失败：

```text
用户: 重构登录
助手: 先读 auth.ts          ← 短摘要
工具: 文件内容              ← 短摘要
助手: 开始改 session        ← 短摘要
工具: 修改结果              ← 短摘要
助手: 测试失败              ← 从这里原样保留
工具: 失败日志              ← 原样保留
助手: 还在查这个失败        ← 当前叶子，原样保留
```

两份摘要分开请求。

切点之前的历史仍用六段格式：Goal、Constraints、Progress、Key Decisions、Next Steps、Critical Context。已有上一份摘要就让模型更新它。如果这句用户消息之前没有别的内容，历史部分写成 `No prior history.`

被切开的前半段只写三节，并说明后面的消息另行保存，不要重建，也不要推测：

- Original Request：用户当时要做什么
- Progress So Far：这段里已经做的决定和完成的工作
- Context Needed to Continue：看懂后面原文所需要的信息

两份结果拼成一条摘要：

```text
<历史的完整摘要，或 No prior history.>

---

**Turn Context (split turn):**

<前半段的三节短摘要>

<read-files> 和 <modified-files>
```

文件列表是程序从两段里的 `read`、`write`、`edit` 调用提取后接上去的。

拼完之后，模型看到的是系统提示、这条合并摘要，然后是「测试失败」以及它后面的原文。那句「重构登录」不会再以原文出现，只留在短摘要的 Original Request 里。

**问：** 这三段是不是可以理解成：之前的完整轮、这一轮前一部分、这一轮后面的内容？

**答：** 可以。前两段都会被摘要。这句用户消息之前的完整轮次用六段式摘要；更早已经有过摘要时，这次是在旧摘要上更新。这一轮切点之前的内容用三节短摘要。第三段不摘要，从切点上的助手消息一直到当前叶子，都原样发给模型。

## 7. 切点能落在哪里

**问：** 切割点唯一的限制就是不把工具和结果分开吗？

**答：** 工具调用和它的结果必须留在同一侧，这是硬规则，但切点还能落在哪里也有限制。

切点只能落在这些记录上：用户消息、助手消息、bash 执行、自定义消息、分支摘要、压缩摘要。工具结果不能当切点。

从最新记录往回累加，直到凑满要保留的 token。如果正好落在工具结果上，切点会挪到旁边一条合法记录：

- 这些工具结果后面还有助手消息时，切点往后挪，调用和结果一起进摘要。
- 工具结果已经是这一段的末尾时，切点退回发出调用的那条助手消息，调用和结果一起原样保留。

平时切点落在一条用户消息上，也就是一轮的开头。只有这一轮本身超过保留预算时，切点才会落到这轮内部的某条助手消息上。

**问：** 消息类型不就 user、assistant、tool call、tool result 四种吗？

**答：** 发给模型的对话内容主要是这几类，但 tool call 通常不是独立的一条消息，而是嵌在 assistant 消息里面的一个块。Pi 的会话文件里还有别的记录，切点规则按会话记录来：

- bashExecution：Pi 自己执行的 shell 命令记录
- custom：扩展插入的自定义消息
- branchSummary：切换分支时留下的摘要
- compactionSummary：上一次压缩生成的摘要

用户消息、bash 执行、自定义消息、分支摘要和压缩摘要都可以作为一轮的开头。助手消息也可以当切点，但那样就是从一轮中间切开。tool result 不能当切点。

**问：** 看这些类型，是不是只要不把 tool call 和 tool result 分开就行了？

**答：** 对。这些记录里，唯一不能切开的一对就是助手消息里的 tool call 和紧跟在它后面的 tool result。其余类型都可以当切点，它们之间没有必须绑在一起的限制。

## 8. tool call 放在哪条消息里

**问：** 进入 LLM 的 assistant 消息可以带 tool call 吗？之前了解到通常不带。

**答：** Pi 里带。一条 assistant 消息的 `content` 是数组，里面可以同时有文本、thinking 和 tool call。定义在 `packages/ai/src/types.ts`：

```typescript
interface AssistantMessage {
  role: "assistant";
  content: (TextContent | ThinkingContent | ToolCall)[];
}
```

`convertToLlm` 遇到 assistant 会原样传下去，不会把 tool call 拆成另一条消息。工具返回是后一条独立的 `toolResult` 消息，用 `toolCallId` 指回那个块。

所以一轮在 Pi 里是：

```text
assistant: [文本?, thinking?, toolCall, toolCall]
toolResult
toolResult
```

「assistant 通常不带 tool call」指的是另一种存法：有的接口把 `tool_calls` 放在 `content` 旁边，文本可以为空；本仓库则把 `tool_call` 存成和消息并列的独立条目。

**问：** 看本仓库这次请求，tool call 没有放在用户消息里面。

**答：** 对。在这份 `ModelRequest` 里，`tool_call` 不在用户消息里，也不在助手文本里。它是 `items` 里单独的一项。

「what time is it?」这一轮的顺序是：

```text
message user        what time is it?
reasoning           模型的思考
tool_call           run_command / date
tool_result         FileNotFoundError
```

这是发给适配器之前的统一结构。送到厂商时会再转换一次：

- OpenAI Responses 仍然是独立的 `function_call`，不放进任何一条 user 或 assistant 消息。
- Chat Completions 兼容接口会把它包成一条 `role: assistant`、`content: null`、另带 `tool_calls` 字段的消息。
- Anthropic 会把它包成一条 assistant 消息，内容是一个 `tool_use` 块。对应的 `tool_result` 放进后面的 user 消息。

## 9. 摘要后面的文件清单

**问：** `<read-files>` 和 `<modified-files>` 是什么？

**答：** 这是 Pi 在摘要正文后面另外接上的两段文件清单。摘要模型不写这两段。程序从被压缩的工具调用里提取路径，再拼到摘要末尾。

只统计三种工具：`read`、`write`、`edit`。写过或改过的路径放进 `<modified-files>`。只读过、没有再被写或改的路径放进 `<read-files>`。同一文件两边都出现时，只留在修改列表里。

```text
<read-files>
src/auth.ts
src/session.ts
</read-files>

<modified-files>
src/login.ts
</modified-files>
```

没有读过或改过文件时，这两段都不会出现。

**问：** 只有清单，没有内容吗？

**答：** 只有路径，没有文件内容。每一行是一个路径。

**问：** 「文件正文留在被压缩掉的工具结果里」是什么意思？

**答：** 文件正文原来写在「读文件」的工具结果里。压缩之后，这段工具结果不再发给模型，摘要里也不抄正文。

压缩前，模型看到的是：

```text
助手: 调用 read("src/login.ts")
工具结果: export function login() { ...整段源码... }
```

这段源码只存在于那条工具结果中。压缩后，摘要末尾只留下 `src/login.ts`。下一轮看不到 `login()` 的源码。那条带源码的工具结果还在会话文件里，但已经不在这次请求中。模型要再看内容，就按这个路径重新读文件。

**问：** 是不是压缩之后文件结果就没了，所以提供一份清单？文件读取的正文会原封不动进摘要吗？

**答：** 前半句对。压缩之后，原来的读文件结果不再发给模型，摘要末尾只留路径。

文件正文不会原封不动进摘要。摘要模型看到的工具结果最多只有开头 2000 个字符，然后写成 Goal、Progress、Decisions 这些章节。提示词要求保留准确的路径、函数名和错误信息，没有要求把文件内容照抄进去。

**问：** 这里只保留文件路径，工具执行的脚本结果就没了？

**答：** 对。压缩后的请求里不再带脚本的原始输出。`<read-files>` 和 `<modified-files>` 里也只有 `read`、`write`、`edit` 的路径，没有命令的 stdout。

摘要正文里可能留下一句结论，比如哪条命令失败、错误信息是什么。完整输出不在下一轮上下文里。那条原始工具结果还在会话文件中，只是这次不会发给模型。

**问：** 如果不把文件路径贴进去，会有什么问题？

**答：** 压缩之后，模型看不到以前读过、改过哪些文件。摘要是另一个模型写的，它可能把具体路径写成「登录相关的文件」，或者漏掉。

没有准确路径，模型要继续改文件，就得重新搜索，可能搜错，也可能把已经改过的文件当成还没动过。清单把只读过的路径和已经改过的路径分开，下一轮可以直接按路径再打开。

**问：** 这份清单是不是也会越来越长，没有删除机制吗？

**答：** 会越来越长。同一条路径不会重复出现，但没有按时间、条数或「这个文件已经不相关」把路径删掉的机制。

每次压缩先把上一份清单里的路径全部抄过来，再加上这次新碰到的路径。一个文件先被读、后来又被改，会从 `<read-files>` 挪到 `<modified-files>`，路径本身还在。

摘要正文可以删掉不再相关的句子。这两份清单是程序接在正文后面的，不交给摘要模型编辑。正文里删掉的路径，下一轮压缩仍会从上一份清单里抄回来。

**问：** 没有任何删除机制，就是无限加长？

**答：** 对。路径一旦进了清单，之后的压缩只会把它继续带上。新碰到的文件会不断加进来，清单只增不减。

**问：** 为什么摘要完要把读写文件列表单独列出来？

**答：** 摘要是让模型用自己的话把过程缩写成一段话，具体路径可能被漏掉或说错。这份清单不经过模型改写，直接从读文件、写文件、改文件的调用里把路径列出来，贴在摘要后面。

一次只碰两三个文件时，摘要里通常已经写了路径，清单几乎是重复的。会话很长、碰过几十个文件时，正文留不下这些路径，清单才明显有用。代价是路径只增不减。会话要是扫过整个仓库，清单自己也会变长。

**问：** 我的理解是，摘要是语义上的压缩，具体信息没法保证还原，所以才贴这份清单。对吗？

**答：** 对。

**问：** 为什么不用提示词约束模型不能改路径？模型写代码都能逐字输出，这个要求应该做得到。是因为摘要任务和生成任务不一样吗？

**答：** Pi 的提示词里已经要求保留路径。清单仍然另贴，是因为这句话约束不住摘要该做的事。

写代码时，模型要交出的就是那些字符，漏一个字符程序就跑不了，所以它会尽量逐字写完。摘要的要求相反：提示词同时说每一节都要短，更新旧摘要时还说不再相关的内容可以删掉。模型于是会把十个路径收成「改了登录相关文件」，或者漏掉它觉得不重要的那几个。这不是它写不出精确字符，而是这个任务在要求它丢掉细节。

路径一旦写错一个字母，下一轮就会打开错误的文件。从工具参数里直接列出路径，不经过模型改写，就不会出现这种错误。提示词负责让正文尽量记住路径，清单负责在模型漏掉或写错时仍然有一份准确的列表。

**问：** 之前给的压缩提示词里好像没有「保留路径、写短一点、可以删掉不再相关的内容」。

**答：** 那几句不在系统提示词里。系统提示词只要求按指定格式写摘要、不要接着聊天。这几句写在同一次请求后面的用户消息里。

第一次压缩的结尾是：

```text
Keep each section concise. Preserve exact file paths, function names, and error messages.
```

更新已有摘要时还有：

```text
- PRESERVE exact file paths, function names, and error messages
- If something is no longer relevant, you may remove it

Keep each section concise. Preserve exact file paths, function names, and error messages.
```

文件清单是贴在模型写完的摘要后面的，不在这两段提示词里。

## 10. 压缩时发给摘要模型的完整内容

**问：** 把输入给 LLM 的信息完整给出来。

**答：** 压缩时发给摘要模型的是一次独立请求。系统提示词固定，用户消息里放对话和格式要求。文件清单不在这次请求里。这次请求不带工具。

系统提示词：

```text
You are a context summarization assistant. Your task is to read a conversation between a user and an AI assistant, then produce a structured summary following the exact format specified.

Do NOT continue the conversation. Do NOT respond to any questions in the conversation. ONLY output the structured summary.
```

对话先被收成纯文本。工具结果只保留开头 2000 个字符，多出来的部分换成截断说明。

第一次压缩，用户消息是：

```text
<conversation>
[User]: ...
[Assistant thinking]: ...
[Assistant]: ...
[Assistant tool calls]: read(path="src/login.ts"); edit(path="src/login.ts", ...)
[Tool result]: ...

[... 1234 more characters truncated]
</conversation>

The messages above are a conversation to summarize. Create a structured context checkpoint summary that another LLM will use to continue the work.

Use this EXACT format:

## Goal
[What is the user trying to accomplish? Can be multiple items if the session covers different tasks.]

## Constraints & Preferences
- [Any constraints, preferences, or requirements mentioned by user]
- [Or "(none)" if none were mentioned]

## Progress
### Done
- [x] [Completed tasks/changes]

### In Progress
- [ ] [Current work]

### Blocked
- [Issues preventing progress, if any]

## Key Decisions
- **[Decision]**: [Brief rationale]

## Next Steps
1. [Ordered list of what should happen next]

## Critical Context
- [Any data, examples, or references needed to continue]
- [Or "(none)" if not applicable]

Keep each section concise. Preserve exact file paths, function names, and error messages.
```

已经有上一份摘要时，用户消息是：

```text
<conversation>
...新进入本次压缩的对话...
</conversation>

<previous-summary>
...上一份摘要原文...
</previous-summary>

The messages above are NEW conversation messages to incorporate into the existing summary provided in <previous-summary> tags.

Update the existing structured summary with new information. RULES:
- PRESERVE all existing information from the previous summary
- ADD new progress, decisions, and context from the new messages
- UPDATE the Progress section: move items from "In Progress" to "Done" when completed
- UPDATE "Next Steps" based on what was accomplished
- PRESERVE exact file paths, function names, and error messages
- If something is no longer relevant, you may remove it

Use this EXACT format:

## Goal
[Preserve existing goals, add new ones if the task expanded]

## Constraints & Preferences
- [Preserve existing, add new ones discovered]

## Progress
### Done
- [x] [Include previously done items AND newly completed items]

### In Progress
- [ ] [Current work - update based on progress]

### Blocked
- [Current blockers - remove if resolved]

## Key Decisions
- **[Decision]**: [Brief rationale] (preserve all previous, add new)

## Next Steps
1. [Update based on current state]

## Critical Context
- [Preserve important context, add new if needed]

Keep each section concise. Preserve exact file paths, function names, and error messages.
```

用户执行 `/compact 关注点` 时，上面这段末尾再加：

```text
Additional focus: 关注点
```

一条用户消息被从中间切开时，前半段另发一次请求。系统提示词不变，用户消息是：

```text
# Conversation
...这一轮切点之前的内容...

# Instructions
The messages above are earlier context from an ongoing conversation. Later messages are stored separately and do not need to be reconstructed.

Create a concise checkpoint of the user's request and the progress shown above. This checkpoint will be placed before the later messages so the conversation can continue with the necessary context.

## Original Request
[What did the user ask for?]

## Progress So Far
- [Key decisions and work completed in these messages]

## Context Needed to Continue
- [Information from these messages needed to understand the later work]

Only summarize information explicitly present above. Do not infer or recreate later messages.
```

模型返回摘要正文后，程序再把 `<read-files>` 和 `<modified-files>` 接在末尾。
