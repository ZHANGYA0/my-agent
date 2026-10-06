# 优秀 Agent 的上下文管理调研

> 调研日期：2026-09-23
> 对象：Claude Code、ChatGPT、Pi coding agent、Hermes Agent
> 用途：对照这些系统如何把有限上下文窗口用在长会话上，区分「当轮工作记忆」「有损压缩」「跨会话记忆」和「原文可检索」

本文只写公开文档、官方帮助中心和可阅读源码里能核对的行为。ChatGPT 消费端没有公开当轮对话的压缩算法，文中会标明「产品公开行为」和「开发者 API 公开机制」，不把第三方猜测写成事实。

## 1. 先看共同结构

这四个系统解决的不是同一个问题，但都把上下文拆成几层，而不是把全部历史原样塞进下一次请求。


| 层      | 回答的问题           | 典型做法                                 |
| ------ | --------------- | ------------------------------------ |
| 稳定前缀   | 每次请求开头哪些内容几乎不变  | 系统提示、工具定义、项目说明。放在最前，方便前缀缓存           |
| 当轮工作记忆 | 这次任务模型必须看见的近期原文 | 保留最近若干 token 或最近若干条消息，工具调用和结果成对保留    |
| 有损压缩   | 窗口快满时如何继续       | 用摘要替换旧对话，或由服务端生成不透明的 compaction item |
| 外置与截断  | 大文件、大工具输出怎么进窗口  | 分页读取、预览加引用、子代理隔离、把全文留在会话库里           |
| 跨会话记忆  | 新会话开始时还知道什么     | 短小、可编辑的记忆文件或记忆摘要，不把旧会话全文注入           |
| 按需找回   | 摘要丢了细节之后怎么办     | 全文搜索旧会话、展开摘要节点、重新读文件                 |


真正拉开差距的是后面三件事：

1. 摘要是可读、可审计的，还是服务端加密、调用方不可解释的。
2. 被压缩掉的原文是否还在，以及模型能不能自己把它找回来。
3. 稳定前缀会不会在每一轮被改写。前缀一变，缓存整段失效。



## 2. Claude Code

Claude Code 把一次会话的上下文当成持续累积的工作集：系统提示、项目说明、工具定义、对话、工具输入和工具输出都留在同一窗口里，轮与轮之间不重置。官方对缓存的描述很直接：模型本身不记得上一次请求，每次都重发完整上下文，只靠前缀缓存避免重复计费。

来源：

- [Explore the context window](https://code.claude.com/docs/en/context-window)
- [How Claude remembers your project](https://code.claude.com/docs/en/memory)
- [How Claude Code uses prompt caching](https://code.claude.com/docs/en/prompt-caching)
- [Model configuration](https://code.claude.com/docs/en/model-config)
- [How the agent loop works](https://code.claude.com/docs/en/agent-sdk/agent-loop)
- [Tools reference](https://code.claude.com/docs/en/tools-reference)



### 2.1 会话开始时装进窗口的东西

用户还没打字，上下文里已经有：

- 系统提示和输出风格；
- 项目根目录的 `CLAUDE.md`，以及可选的 `AGENTS.md`；
- 未限定路径的 rules；
- auto memory 的 `MEMORY.md` 索引；
- MCP 工具名和 skill 描述。skill 正文默认不进初始上下文，调用时再加载。

`CLAUDE.md` 是人写的持久指令，整文件加载。官方建议单文件控制在约 200 行以内，因为越长越占窗口，模型也越不容易遵守。路径限定的 rules 和子目录里的 `CLAUDE.md` 不在启动时全量加载，而是在 Claude 读到匹配文件时进入消息历史。

Auto memory 是 Claude 自己写的笔记，按 git 仓库存在本机 `~/.claude/projects/<repo>/memory/`。入口文件 `MEMORY.md` 每次会话只加载前 200 行或前 25KB，以先到者为准。超出部分下次启动不会进入上下文。写超限时写入仍然成功，但 Claude Code 会要求它把细节挪到 topic 文件、把索引改短。

这两类内容都被当成上下文，不是强制策略。要无条件拦住某个动作，官方要求用 `PreToolUse` hook，而不是写进 `CLAUDE.md`。

### 2.2 工作中如何避免把窗口填满

Claude Code 的主策略不是提前把旧对话摘要掉，而是减少进入主会话的体积：

- **Read 分页。** 整文件超过 token 上限时，只返回第一页，并带 `PARTIAL view`，告诉模型用 `offset` / `limit` 继续读。显式带了 offset 或 limit 仍超限，则直接报错，不再静默截断。
- **图片缩小后再送入。** 大图会按模型限制缩放和重压缩。PDF 超过 10 页按页范围读，一次最多 20 页。
- **WebFetch 先抽取再返回。** 页面先转 Markdown，再由一个小模型按 prompt 抽取。Claude 看到的通常是抽取结果，不是网页原文。大页面在抽取前还有固定字符上限。官方明确说这是有损的。
- **子代理隔离。** `Agent` 工具启动的子代理有自己的上下文窗口、自己的系统提示和自己的模型窗口大小。中间的工具调用和结果留在子代理里，父会话只收到一条最终文本。子代理默认不继承父会话的 auto memory。SDK 还说明：子代理不看到父会话的历史，父侧只增长那条结果。
- **MCP schema 延迟加载。** 默认不把全部 MCP 工具 schema 放进每次请求；在部分托管环境或非官方 base URL 上会退回启动时全量加载。
- **计划、技能、hook 输出按消息追加。** 它们追加在对话层，不改写系统提示，因此不把已缓存的前缀整段打掉。



### 2.3 压缩：自动、手动、局部

窗口接近上限时自动压缩，会话不会因为写满而结束。手动 `/compact` 可以附带焦点，例如 `/compact focus on the auth bug fix`，让摘要偏向用户指定的内容。`/rewind` 还可以从某条消息起做局部摘要。`/clear` 用于切换无关任务，避免旧对话挤占下一段工作。

自动触发点由模型窗口决定，也可以改：

- `/autocompact 500k` 把阈值写入用户设置 `autoCompactWindow`，范围 100K 到 1M，并且不会超过模型真实窗口。
- 单次启动用 `--autocompact`。
- 脚本和云环境用 `CLAUDE_CODE_AUTO_COMPACT_WINDOW`，它的优先级最高。
- 未设置时，多数会话在到达模型上下文上限时压缩。原生 1M 窗口的模型（Sonnet 5、Fable、Anthropic API 上的 Opus 4.7 及更新模型）默认大约在 967K 压缩。`CLAUDE_CODE_DISABLE_1M_CONTEXT=1` 会把这些模型按 200K 处理。
- 压缩请求继承当前会话的 extended thinking 配置。thinking 只影响摘要怎么写，不改变会话设置。
- 回退模型时，压缩不会落到比主模型更小的窗口上，避免摘要阶段先把对话截断。

压缩之后，哪些内容还在，取决于它当初怎么加载：


| 内容                                        | 压缩之后                                                              |
| ----------------------------------------- | ----------------------------------------------------------------- |
| 系统提示、输出风格                                 | 仍生效，它们不属于消息历史                                                     |
| 项目根 `CLAUDE.md`、未限定路径的 rules              | 从磁盘重新注入                                                           |
| Auto memory                               | 从磁盘重新注入                                                           |
| Git status                                | 重新读一份                                                             |
| Plan mode 写下的计划                           | 从磁盘重新注入                                                           |
| 已调用的 skill 正文                             | 重新注入。单个 skill 最多 5,000 token，合计最多 25,000 token，超预算时丢掉最旧的。截断保留文件开头 |
| 路径限定 rules、子目录 `CLAUDE.md`                | 随消息历史被摘要掉，直到再次读到匹配文件                                              |
| 读过或改过的文件                                  | 最多重读 5 个，按最近修改优先。超过 5,000 token 的文件只留路径引用                         |
| 仍在跑的后台命令和后台子代理                            | 继续跑，并提醒模型不要再启动一份                                                  |
| 早先 hook 加进对话的内容                           | 和对话一起被摘要                                                          |
| `source` 匹配 `compact` 的 SessionStart hook | 压缩后再跑，输出进入压缩后的上下文                                                 |


官方因此建议：必须跨压缩存活的规则，不要只放在对话里，也不要只放在带 `paths:` 的 rule 里，应放到项目根 `CLAUDE.md`。压缩器会读 `CLAUDE.md`，所以可以在里面写「摘要时必须保留目标、路径、测试结果和决策」。标题没有魔法字符串，压缩器按意图匹配。`PreCompact` hook 的 `trigger` 是 `manual` 或 `auto`，适合在摘要前把完整 transcript 归档。

`/context` 按类别显示当前占用，包括实际加载了哪些 memory 文件。`/memory` 用来打开和编辑这些文件。

### 2.4 前缀缓存

请求按「很少变化的内容在前」排列：

1. 系统提示和工具定义。工具集合变化时整段失效。
2. 项目上下文：`CLAUDE.md`、auto memory、未限定路径的 rules。会话开始、`/clear`、`/compact` 之后重建。
3. 对话、回复和工具结果。每轮只在末尾追加。

前缀匹配是精确的。中间插入或改写会导致其后全部重算，没有按文件分段的缓存。对话层变化不会打掉系统提示和项目上下文。换模型会整段失效，因为缓存按模型隔离。多数模型上改 effort 也会失效。

官方建议在会话开头选定模型和 effort，把 `/compact` 留到任务之间的自然边界。压缩本身会重建项目上下文缓存，紧接着的一轮更慢、更贵。

Claude Code 没有公开压缩摘要的固定 JSON schema。公开合同是「替换旧消息、保留近期交换和关键决策，再把磁盘上的持久上下文重新注入」。

## 3. ChatGPT

ChatGPT 是对话产品，不是公开源码的编码运行时。能核对的是两套机制：消费端如何跨聊天记住用户，以及 OpenAI Responses API 如何压缩一次长上下文。不要把 API 的 compaction item 理解成 ChatGPT 界面里那份可读的 Memory summary。

来源：

- [Memory FAQ](https://help.openai.com/en/articles/8590148-memory-in-chatgpt)（帮助中心，调研时显示约 13 天前更新）
- [Compaction](https://developers.openai.com/api/docs/guides/compaction)
- [OpenAI Agents SDK sessions](https://openai.github.io/openai-agents-python/sessions/)



### 3.1 一次聊天里的窗口

当前聊天受模型上下文窗口限制。窗口里的内容包括这条对话已经发送的消息，以及产品为这次回答注入的个性化上下文。帮助中心没有公开：旧消息在窗口将满时是被摘要、被截断，还是由服务端不透明压缩。因此不能把它写成和 Claude Code、Pi 一样的客户端摘要算法。

临时聊天（Temporary Chat）不使用已有记忆，也不写入新记忆。

### 3.2 跨聊天记忆：正在切换的两套产品

帮助中心同时描述了正在铺开的新记忆，以及仍可退回的旧记忆。

**新记忆系统**面向 Plus、Pro，并从美国开始扩展到更多套餐和地区。它的公开行为是：

- 从聊天、文件和已连接应用里自动记住有用上下文，用来个性化后续回答。
- 用户看到的是一份 **memory summary**。摘要会自动更新，并标明最近更新时间，例如「2 hours ago」。
- 摘要不是全部记忆。帮助中心写明：底层是对过往聊天的持续综合，范围可能比摘要里列出来的条目更宽；有些细节因为相关性或展示策略不会出现在摘要里。
- 用户可以在摘要底部输入修改、划选文字做局部纠正，或选择 “Don’t mention this again”。后者减少以后被提起，但不是删除。彻底删除要清掉所有来源：过往聊天、归档聊天、文件、记忆摘要，以及可能含有该信息的已连接应用。
- 回答下方的来源图标可以显示这次个性化用到了哪些来源，例如 custom instructions、过往聊天、文件、记忆。来源视图不保证列出每一个影响因素。共享聊天不展示这些来源。
- 个性化不是每次请求都搜完整历史。产品会在它判断「额外个人上下文可能改进回答」时才去找，界面上分别显示 remembering 和 personalizing。免费档使用的过往聊天集合更小。

旧系统把记忆拆成两个开关，帮助中心仍保留这段说明：

- **Reference saved memories：** 用户明确要求记住的事实，或模型判断值得留下的事实。它类似 custom instructions，但是模型可以自己更新、合并、删除。只要不删，后续回答都会考虑。存储和聊天历史分开，删掉某次聊天不会自动删掉从中抽出的 saved memory。Plus / Pro 可以自动把较不相关的记忆放到后台，依据包括新旧和被谈论的频率，避免记满。
- **Reference chat history：** 从过往聊天里引用有用信息，没有存储条数上限。它会随「现在什么更有用」而变化，不保证记住每个细节。关掉这个开关会删除由此记住的信息，并在 30 天内从系统中清除。关掉 saved memories 会同时关掉 chat history 引用；反过来，saved memories 开着时仍可以单独关掉 chat history。

Custom instructions 继续负责「你希望它知道什么、如何回答」。对话里顺带说出的事实走记忆，不走 custom instructions。

### 3.3 开发者 API：不透明压缩

Responses API 的压缩和上面的可读记忆摘要是两条线。

**服务端自动压缩。** 创建 response 时设置 `context_management: [{ type: "compaction", compact_threshold: N }]`。渲染后的 token 超过阈值时，服务端在同一次流里发出加密的 compaction item，并在继续推理前裁掉更早的上下文。`store=false` 时这条路径兼容 ZDR。compaction item 携带继续所需的先前状态和 reasoning，官方写明它是不透明的，不打算让人读懂。

后续有两种接法：

- 无状态数组：把输出 item 追加进下一次 input。延迟优化是只保留最近一个 compaction item 及其后的 item，更早的原文可以丢掉。
- `previous_response_id`：每轮只传新的用户消息。不要再手工裁剪，服务端自己带着 compaction item。

**独立端点** `POST /responses/compact`**。** 调用方把仍然放得进窗口的完整 input 交出去，拿回一份新的压缩窗口。返回值通常不只一条 compaction item，还包含应保留的原文 item。官方要求原样作为下一次 `/responses` 的 input，不要再裁。

Agents SDK 的 `OpenAIResponsesCompactionSession` 用这个 compact 端点包装底层 session，可在每轮结束后按 `should_trigger_compaction` 自动压缩。它不能和 `OpenAIConversationsSession` 叠用，因为两者用不同方式管理历史。

这个设计和 Claude Code、Pi、Hermes 默认压缩器的差别是：调用方拿不到一份可校验的 Goal / Decisions / Files 摘要，连续性依赖服务端加密状态。好处是 reasoning 可以一起带走，调用方也不必自己写摘要 prompt。代价是不能审计摘要是否编造，也不能用自己的规则拒绝一份不合格摘要。

## 4. Pi

Pi 指 [Pi coding agent](https://pi.dev/docs/latest/compaction)。实现在 `badlogic/pi-mono` 的 `packages/coding-agent`，文档站是 pi.dev。它把会话存成带 `id` / `parentId` 的 JSONL 树，压缩、分支摘要和原文都是树上的 entry，而不是覆盖旧文件。

来源：

- [Compaction](https://pi.dev/docs/latest/compaction)
- [Session file format](https://pi.dev/docs/latest/session-format)
- [Using Pi](https://pi.dev/docs/latest/usage)
- [Skills](https://pi.dev/docs/latest/skills)



### 4.1 启动时的上下文

Pi 在启动时加载 `AGENTS.md` 或 `CLAUDE.md`，来源包括：

- `~/.pi/agent/AGENTS.md`
- 从当前目录向上的父目录
- 当前目录

某层目录如果有 `AGENTS.override.md`，这一层用它代替 `AGENTS.md` / `CLAUDE.md`，其他目录的文件仍按层叠加。可用 `--no-context-files` 关掉。

技能只在系统提示里放名称和描述。模型判断相关时再用 `read` 加载完整 `SKILL.md`。`disable-model-invocation: true` 的技能不出现在系统提示里，只能由用户用 `/skill:name` 调起。项目级技能要等目录被信任之后才加载。

### 4.2 会话树和上下文重建

`buildContextEntries()` 从当前叶子走到根，得到当前分支上的有效 entry。`buildSessionContext()` 再把它变成发给模型的消息。压缩 entry 不删除更早的 JSONL 行。重建时，压缩摘要替换 `firstKeptEntryId` 之前的内容，从该 entry 起的原文继续原样发送。被省略的原始 entry 仍留在文件里，但不参与切分点、摘要、检查点和 token 估算。

这和「把 RunState.items 切片替换掉」不同：事实日志保持追加，上下文是对这条链的投影。

### 4.3 自动压缩

触发条件：

```text
contextTokens > contextWindow - reserveTokens
```

默认 `reserveTokens` 是 16384，给模型回复留空。`keepRecentTokens` 默认 20000，这段最近原文不被摘要。两者都可以在 `~/.pi/agent/settings.json` 或项目 `.pi/settings.json` 里改，也可以按精确的 `provider/modelId` 覆盖。`reserveTokens` 同时影响摘要输出上限，并受模型最大输出 token 限制，不只是触发阈值。1M 窗口的模型把 `reserveTokens` 调到 400000 时，压缩大约在 600K 以上触发，最近 20K 仍按原文保留。

检查时机：

- 工具结果追加之后、下一次助手回复之前，在 `prepareNextTurn` 里压缩，然后再做 steering 轮询。
- 若这批工具已经结束本轮运行，且没有排队消息，则跳过这次检查。
- 新的用户消息之前也会检查。
- 底层运行结束后，provider 的 context overflow，或过早的 `stopReason: "length"`，可以触发一次 compact-and-retry。带工具调用的 length 响应会保留合成的失败 tool result，走普通调度，不强制结束。

手动命令是 `/compact [instructions]`，可选说明用来聚焦摘要。

算法：

1. 从最新消息往回走，累计 token，直到凑满 `keepRecentTokens`，得到切割点。
2. 取出「上次保留边界」到切割点之间的消息。
3. 用结构化格式生成摘要。如果已有上一份摘要，把它作为迭代上下文传进去，而不是从零摘要。
4. 追加 `CompactionEntry`，记下 `summary`、`firstKeptEntryId`、`tokensBefore` 和生成摘要的 usage。
5. 下次请求使用「摘要 + 从 `firstKeptEntryId` 起的消息」。

重复压缩时，被摘要的跨度从上一份的 `firstKeptEntryId` 开始，不是从压缩 entry 自己开始。这样，上一轮幸存的原文会进入下一次摘要，而不是永久停在「已保留、不再被总结」的状态。`tokensBefore` 按重建后的投影重算。

切割点只能落在 user、assistant、BashExecution 或自定义消息上，不能落在 tool result 上，避免工具调用和结果拆开。正常情况下按 user-message span 切：一条用户消息加上它之后、下一条用户消息之前的所有轮次。如果单个 span 已经超过 `keepRecentTokens`，切割点会落到这个 span 内部的某条 assistant 消息。这时 Pi 生成两份摘要再合并：更早历史的摘要，以及这个 span 前缀的摘要。

摘要请求会关掉 prompt-cache 写入。官方理由是这种一次性 prompt 不太会复用。

### 4.4 摘要长什么样

压缩摘要是可读 Markdown，而不是加密 blob：

- Goal
- Constraints & Preferences
- Progress：Done / In Progress / Blocked
- Key Decisions，带理由
- Next Steps
- Critical Context
- `<read-files>` 和 `<modified-files>`

文件列表从被摘要消息的工具调用里抽取，并沿默认压缩链累积。扩展自己提供的摘要如果 `fromHook` 为 true，Pi 不自动继承它的文件列表。

送给摘要模型之前，`serializeConversation()` 把对话收成纯文本角色标签，例如 `[User]`、`[Assistant]`、`[Assistant tool calls]`、`[Tool result]`，避免摘要模型把它当成一场要继续的对话。工具结果在序列化时截到 2000 字符。

`CompactionEntry.details` 默认为 `{ readFiles, modifiedFiles }`。扩展可以在 `session_before_compact` 里取消压缩，或交回自己的 summary、`firstKeptEntryId` 和 usage。失败或取消会触发 `session_compact_failed`。

### 4.5 分支摘要

`/tree` 切换分支时，Pi 可以摘要你离开的那一支。它找新旧位置的最深公共祖先，收集被放弃叶子到祖先之间的 entry，按 token 预算从新到旧纳入，再生成摘要，追加成 `BranchSummaryEntry`。分支摘要的章节停在 Next Steps，没有 Critical Context，但同样累积读写文件列表。`session_before_tree` 可以取消跳转，或在用户同意摘要时替换摘要内容。

### 4.6 失败与缓存

overflow / length 恢复的顺序是：先持久化最终助手响应，跑完 `turn_end` 和 `agent_end`，再补上让失败尝试不可见的 context edit，然后才 `session_before_compact` 并追加压缩。压缩失败时保留这些省略编辑，不追加压缩，也不做内部重试。原始 transcript、导出、计费和历史搜索仍能看到被省略的那次尝试。

Pi 本体会发 cache breakpoint，但默认不保证系统提示在扩展注入后仍然逐字节稳定。社区扩展（例如 prompt-cache epoch、cache guardian）把「冻结系统提示、变更改成追加消息」做成可选层。这不是核心压缩算法的一部分。

## 5. Hermes Agent

Hermes Agent 是 Nous Research 的可自托管 agent。默认上下文引擎是有损的 `ContextCompressor`；记忆、会话搜索和可选的 Lossless Context Management 插件是另外的层。压缩策略可以整段替换，因为循环依赖 `ContextEngine` 抽象，而不是把摘要逻辑写死在主循环里。

来源：

- [Context Compression and Caching](https://hermes-agent.nousresearch.com/docs/developer-guide/context-compression-and-caching/)
- [Context Engine Plugins](https://hermes-agent.nousresearch.com/docs/developer-guide/context-engine-plugin)
- [Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)
- [hermes-lcm](https://github.com/stephenschoettler/hermes-lcm)



### 5.1 两道压缩闸门

```text
进入的消息
  → Gateway session hygiene     大约 85% 上下文，粗估或上次真实用量
  → Agent ContextCompressor     默认 50% 上下文，循环内、尽量用真实 token
```

Gateway 层在 agent 处理消息之前运行，用来接住隔夜积累、网关重启后变大的 Telegram / Discord 会话。它至少要有 4 条历史，并且压缩功能开着。阈值故意高于 agent 自己的 50%：两边都设成 50% 时，长网关会话每一轮都会过早压缩。token 来源按顺序是上一轮 API 报告值、持久化在 session 行上的 usage anchor、最后才是字符粗估。

Agent 层才是主路径。每次压缩门（轮次开始、空闲、调用 API 前、工具之后）先问 usage anchor：上次响应的 prompt 与 completion token，加上这次响应之后新追加消息的粗估。anchor 用内容指纹认出那份已计价的 transcript，所以网关每轮从数据库重读历史也不会把 anchor 弄丢。压缩、会话重置和 Codex 原生压缩会清掉它。

没有 anchor 时，内置引擎不会只凭整窗粗估就压缩，而是先发一次请求等 provider 的真实用量。粗估已经超过整窗也不例外，因为估计值不能证明请求一定失败。真正超过阈值的真实用量，以及 provider 返回的 context-length 错误，仍然会压缩。

摘要失败有冷却：60 秒、300 秒、900 秒，逐级上升，记在 `state.db`。冷却期间普通阈值压缩会推迟，避免坏掉的摘要后端每轮重试。两条路不受此限：手动 `/compress` 会清冷却并重试；provider 已经证明窗口溢出时，冷却中仍允许一次有界恢复，否则会话会被永久卡住。

### 5.2 默认压缩算法

`compress()` 分四步：

1. **先剪工具输出，不调用模型。** 受保护尾部之外、超过 200 字符的旧工具结果换成一行占位：`[Old tool output cleared to save context space]`。
2. **划边界。** 头部固定保留系统提示和第一次交流（`protect_first_n` 为 3）。尾部按 token 预算从后往前保留，并且至少保留 `protect_last_n` 条消息，默认 20。至少保留 1 条真正的用户消息；这个保证可以压过 token 预算。边界对齐到工具调用和结果，不从中间切开。
3. **摘要中间段。** 用辅助模型，一次调用，模板和 Pi 接近：Goal、Constraints & Preferences、Progress、Key Decisions、Relevant Files、Next Steps、Critical Context。摘要预算约为被压缩内容的 20%，下限 2,000 token，上限是 `min(上下文的 5%, 12000)`。
4. **组装。** 头部、摘要消息、未改动的尾部。清掉失去配对的 tool result；如果 tool call 的结果被拿掉，则补一条 stub。

后续压缩把上一份摘要交回去，要求更新而不是重写。进行中的事项可以变成已完成，过时信息被删掉。

`tail_mode` 默认是 `lean`，不是按阈值比例留一大段原文。对大窗口模型，`legacy` 会留下 `threshold × target_ratio` 的原文尾部，200K 模型、50% 阈值、0.20 比例时大约 20K；1M 窗口上这个尾部会到 10 万 token 以上。`lean` 把原文尾部夹在上下文的 2.5%，并且有 10K 下限和 25K 上限。连续性改由同一次摘要请求里的四样东西承担：保留标识符的会话日志、用正则抽出的 PR 号 / SHA / 路径 / 错误字符串、按从新到旧预算逐字引用的用户消息，以及指向 `session_search` 的恢复指针。尾部里的旧工具结果还会收成带恢复指针的一行 stub。官方用 500K token 的真实会话做过对比：lean 大约留下 49K，legacy 大约留下 162K。

其他默认值：


| 项                | 默认   | 含义                                                                 |
| ---------------- | ---- | ------------------------------------------------------------------ |
| `threshold`      | 0.50 | 主模型窗口的一半时触发。小窗口模型还有 0.75 的下限抬升                                     |
| `protect_last_n` | 20   | 尾部至少这么多条消息                                                         |
| `in_place`       | true | 在同一个 session id 上改写活跃消息。压缩前的轮次标记为 `active=0, compacted=1`，仍可搜索，不删除 |
| 摘要模型             | 辅助模型 | 官方警告：摘要模型窗口应不小于主模型，否则中间段一次送不进去，压缩会丢掉中间段且没有摘要                       |


Codex OAuth 上的部分 gpt-5.x / Astra 实际窗口被帽在 272K。默认 50% 会在大约 136K 就压缩，所以这些路由自动把阈值抬到 85%。更大的 `-900k` 别名仍用全局阈值。直接 OpenAI 或 Codex 订阅上的 gpt-5.6 还可以选择服务端原生 compaction：本地阈值之下约 8K token 先让服务端压缩，本地压缩器继续当后备。Codex app-server 线程的上下文不归 Hermes 本地摘要器所有，默认改走 app-server 自己的 `thread/compact`。

Anthropic prompt caching 使用最多 4 个 breakpoint：系统提示一个，再加倒数三条非系统消息。压缩后，被替换的中段缓存失效，系统提示缓存还在，滚动窗口大约一两轮后重新建立。官方去掉了压缩前的「上下文压力警告」，因为这会让模型提前放弃复杂任务。

### 5.3 跨会话记忆和会话搜索

压缩解决的是这一次会话太长。跨会话靠两份有硬上限的策展记忆，外加全文搜索。


| 文件          | 作用        | 上限                   |
| ----------- | --------- | -------------------- |
| `MEMORY.md` | 环境、约定、教训  | 2,200 字符，约 800 token |
| `USER.md`   | 用户偏好和沟通方式 | 1,375 字符，约 500 token |


它们存在 `~/.hermes/memories/`，会话开始时作为冻结快照注入系统提示。会话中途用 `memory` 工具增删改会立刻落盘，但要到下一个会话才出现在系统提示里。官方明确说这是为了保住前缀缓存。工具返回值里能看到最新内容。

记忆满了不会自动压缩或静默丢弃。`memory` 工具返回错误和当前条目，要求模型在同一轮里先合并或删除，再重试添加。写入前会扫描提示注入、凭证外传和不可见 Unicode。精确重复条目会被拒绝。

`session_search` 对 `~/.hermes/state.db` 做 FTS5。它返回数据库里的原始消息，不再做一次 LLM 摘要，也不截断。模型可以在命中会话里向前向后翻。记忆大约固定占用 1,300 token，搜索只在需要时发生。

官方把两者的使用时机说得很清楚：单次会话里重要内容还在活上下文中，记忆策展和会话搜索很少该出场；`/new` 这种会话边界才是记忆生效的时候。网关里一条聊天可以跨重启连续数周，如果不主动开新会话，压缩会反复扫越来越长的历史，而「忘掉细节、再从记忆和搜索里找回」这条回路几乎不会发生。

### 5.4 可选的无损上下文插件

`hermes-lcm` 不是默认引擎。用户把 `context.engine` 设为 `lcm` 之后，它替换内置压缩器。它基于 Ehrlich 与 Blackman 2026 年 2 月的 LCM 论文，用插件本地 SQLite 保存原文，再把旧消息收成有深度的摘要 DAG。

活跃上下文变成：系统提示 + 高层摘要节点 + 受保护的新鲜尾部。原文不从存储里删除。模型用工具按预算钻回去，例如 `lcm_grep`、`lcm_describe`、`lcm_expand`、`lcm_expand_query`。展开是分页的，不会把命中的全文一次倒进主提示。大段 base64 和超大工具输出可以外置成 ref，再按 ref 取回。

和内置压缩器的差别是：Hermes 核心也会把压缩前的会话留在 `state.db`，并用 `session_search` 找回；LCM 把「找回」做成当前上下文引擎的一等工具，摘要节点带源消息谱系，钻取不必先跳到另一个会话搜索步骤。默认仍是有损压缩加会话搜索，不是 DAG。

## 6. 对照


|        | Claude Code                        | ChatGPT                                        | Pi                                     | Hermes 默认                               |
| ------ | ---------------------------------- | ---------------------------------------------- | -------------------------------------- | --------------------------------------- |
| 主要问题   | 一个编码会话的窗口                          | 跨聊天的个性化，加上 API 上的长对话                           | 一个可分支编码会话                              | 可自托管的长会话，含网关                            |
| 稳定前缀   | 系统提示、工具、项目 `CLAUDE.md`、auto memory | Custom instructions；记忆摘要在产品侧注入，算法不公开           | 系统提示、分层 `AGENTS.md` / `CLAUDE.md`、技能索引 | 系统提示；记忆快照只在会话开始注入                       |
| 近期原文   | 压缩后保留近期交换；最多重读 5 个最近文件             | 当轮策略未公开                                        | 默认保留最近 20K token                       | lean 尾部约为窗口的 2.5%，夹在 10K–25K；至少 20 条消息  |
| 摘要形态   | 替换旧消息的摘要，schema 未公开；持久文件从磁盘重注      | 产品侧是可读 memory summary；API 侧是加密 compaction item | 可读 Markdown，固定章节，并累积文件列表               | 可读结构化摘要，并迭代更新上一份摘要                      |
| 触发     | 接近模型窗口；1M 模型默认约 967K；可设 100K–1M    | API 由 `compact_threshold` 决定；产品当轮阈值未公开         | `窗口 - 16384`                           | 主循环默认 50%，网关安全网 85%                     |
| 原文是否还在 | 会话可恢复；压缩后的对话细节依赖摘要和重新读取            | 聊天历史还在；记忆摘要不等于全文                               | JSONL 保留全部 entry，上下文投影跳过已摘要区间          | `state.db` 软归档，`session_search` 可翻原文    |
| 大结果    | Read 分页、WebFetch 抽取、子代理隔离          | 产品未公开等价机制                                      | 摘要序列化时工具结果截到 2000 字符                   | 先把旧工具结果换成一行占位                           |
| 跨会话    | `MEMORY.md` 前 200 行或 25KB，仓库本地     | saved memories / chat history，或新的自动综合摘要        | 核心没有等价的短记忆库，靠上下文文件和扩展                  | `MEMORY.md` 2200 字符 + `USER.md` 1375 字符 |
| 缓存策略   | 稳定层在前；压缩和换模型会使缓存失效                 | API compaction 后应只携带 compaction item 之后的内容     | 摘要调用不写缓存；系统提示稳定性留给扩展                   | 冻结记忆快照；Anthropic 用系统提示加滚动三条消息           |
| 可替换性   | hook 可以在压缩前归档或影响摘要                 | API 调用方只能接受不透明 item                            | `session_before_compact` 可取消或替换摘要      | `ContextEngine` 可整个换掉，LCM 是现成替代         |




## 7. 从这些设计里能抽出的原则

1. **持久指令和对话历史分开。** Claude Code 压缩后从磁盘重读 `CLAUDE.md` 和 auto memory。Hermes 把记忆留在系统提示的冻结快照里。只存在于早期对话里的规则，压缩一次就没了。
2. **摘要之前先做便宜的裁剪。** Hermes 先把旧工具输出换成一行。Claude Code 让 Read、WebFetch 和子代理根本不要把全文送进主会话。Pi 在摘要序列化时把工具结果截到 2000 字符。调用模型摘要是最贵的一步。
3. **保留一段近期原文，并且不拆开工具对。** Pi 按 token 保留尾部，Hermes 按条数和 token 同时设下限。两边都拒绝把 tool result 从对应调用上切走。
4. **重复压缩要带着上一份摘要更新，而不是嵌套摘要。** Pi 和 Hermes 都把旧摘要交给下一次摘要模型做修订。嵌套「摘要的摘要」会让错误逐层放大。
5. **有损窗口和无损存储同时存在。** Pi 的 JSONL、Hermes 的 `state.db`、LCM 的消息库都保留原文。窗口里可以只有摘要，找回时再读原文或分页展开。
6. **跨会话记忆要短、可编辑、有上限。** Claude Code 用行数和字节截断索引。Hermes 用字符上限，写超了就报错，让模型自己合并。ChatGPT 旧记忆也会把不那么相关的条目移到后台。没有上限的「永远记住」会把系统提示本身变成第二个上下文问题。
7. **前缀要稳定。** Hermes 故意不在会话中途刷新记忆快照。Claude Code 把项目上下文放在对话之前，计划、技能和 hook 追加在后面。Pi 的社区扩展甚至把系统提示冻结成 epoch。每一轮改写系统提示，缓存命中会掉光。
8. **可读摘要和不可读压缩是两种产品。** Pi 和 Hermes 的摘要能检查、能规定章节、能拒绝不合格输出。OpenAI API 的 compaction item 能带走 reasoning，但调用方不能审查内容。编码 agent 如果要审计「摘要有没有编造路径和结论」，应选择可读摘要，并把原文留在事件日志里。



## 8. 和本仓库当前实现的对应关系

本仓库已经有同一条主线里的前半段：事件是事实源，`RunState.items` 是投影；Run 内 `context.compacted` 做一级结构化摘要；跨 Run 用 `segmented_summary_recent_raw_v1` 保留最近原文并分段摘要；大工具结果外置；摘要标记为 `structure_validated_untrusted`，并且禁止再摘要已有摘要。

和上面四个系统比，当前还没有单独做的是这些公开设计里反复出现的部分：

- 磁盘上的短记忆和项目说明，压缩后从磁盘重注入，而不是只活在对话里。Claude Code 的 `CLAUDE.md` / `MEMORY.md`，Hermes 的冻结 `MEMORY.md` / `USER.md`，都是这一层。
- 压缩前的非模型裁剪。Hermes 会先把旧工具输出换成占位；这里的大结果截断发生在工具返回时，旧的、仍低于字节上限的工具输出会一直留到被整段摘要。
- 按 token 保留尾部，而不是按固定条数。Pi 的 `keepRecentTokens` 和 Hermes 的 lean 尾部都按估算 token 切；本仓库 Run 内保留的是最近 4 条 item。
- 摘要丢失后的钻取工具。Pi 和 Hermes 都把原文留在会话库里；Hermes 另外给了 `session_search`，LCM 给了分页展开。本仓库的原文在事件流里，但模型没有一个受预算约束的「按事件或摘要来源把原文读回来」的工具。
- 前缀缓存友好的稳定系统提示。本仓库会在发现不可信工具结果时改写当次 instructions。这能标出数据边界，也会改变请求前缀。

这些是结构差异，不是对当前实现的缺陷清单。当前实现已经明确选择了可读、可校验、不嵌套的摘要，这一点和 Pi、Hermes 默认引擎一致，和 OpenAI API 的不透明 compaction item 不同。