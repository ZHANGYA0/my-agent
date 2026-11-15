# Skill 渐进式披露与上下文装载：Claude Code、Codex / ChatGPT、Hermes、Pi

核对日期：2026-11-09。

后续研究：[统一考察 Skill、文件与工具结果的恢复必要性](context-recovery-necessity-2026-11-09.md)。本文的实现对比不等于证明本项目需要恢复机制，末节的开发建议仍是待验证候选。

本次只调研，不继续修改本项目的 Skill 执行逻辑。重点区分三件事：如何发现技能、如何将正文交给模型，以及正文在上下文压缩之后如何处理。

Claude Code、Codex / ChatGPT 以当前官方文档为依据；Hermes 与 Pi 进一步核对当前公开源码。没有进行四个产品的实机行为对照，也不将文档未说明的功能判定为不存在。

开源代码固定到本次查询时的 HEAD：

- Hermes：`466591fe65d0257c96083df16fcd39636032304c`。本机原 `hermes-audit-current` 停在 9 月，本报告的结论使用新取得的源码。
- Pi：`7d073328e44337d3292a7db9b0f0308f679c5e97`，仓库为 `earendil-works/pi`，不是同名第三方实现。

## 1. 共同基础与主要分歧

Agent Skills 标准采用三个阶段：启动时暴露名称与用途；匹配任务时加载 `SKILL.md`；执行时按需读取参考资料或使用脚本。这是模型输入的渐进式披露，不要求宿主发现阶段只能读取文件头，也没有规定所有宿主必须采用相同的压缩恢复算法。[Agent Skills 标准概览](https://agentskills.io/home)

| 对比项 | Claude Code | Codex | ChatGPT | Hermes | Pi |
| --- | --- | --- | --- | --- | --- |
| 初始披露 | 名称、说明；目录有独立预算 | 名称、说明、路径；目录有独立预算 | 名称、说明 | 名称、说明、分类；支持分类只显示名称 | 名称、说明、路径的 XML 目录 |
| 自动选择 | 模型决定调用 Skill | 模型根据说明选择 | 模型根据说明选择 | 模型调用 `skill_view` | 模型调用普通文件读取工具 |
| 显式选择 | `/name` 直接调用 | 结构化 `skill` 输入项可直接注入正文 | `@` 选择技能 | `/name` 展开正文；也支持预加载 | `/skill:name` 在发送前展开正文 |
| 正文重复装载 | 相同渲染内容返回简短已加载提示 | 本次文档未确证具体去重策略 | 未公开到此粒度 | 按结果内容哈希去重；压缩后清除去重缓存 | 核对路径中未见 Skill 专属去重 |
| 压缩后的正文 | 按每技能及总预算重新附加 | 本次文档未确证专属恢复策略 | 未公开到此粒度 | 近期正文保护；丢失后留重读标记 | 默认压缩路径是通用摘要与近期消息保留 |

表格是下文证据的归纳；“未确证”不等于“没有”。尤其不能把 Codex 的公开接口行为直接当作 ChatGPT 内部实现。

## 2. Claude Code：预算内重新附加已调用技能

正文被调用后作为一条消息进入会话，并在后续轮次继续存在。再次调用时，相同渲染内容只增加简短提示；参数或动态上下文改变渲染结果时，会再次附加正文。

官方文档明确给出了压缩规则：摘要后重新附加每个技能的最近一次调用，每个最多保留开头 5,000 tokens，共享 25,000 tokens 的总预算，最近调用者优先。因此它也不保证所有已调用技能永远完整保留。关键约束应放在正文前部；被截断时可以重新调用恢复完整内容。[Skill content lifecycle](https://code.claude.com/docs/en/skills#skill-content-lifecycle)

目录本身另外计预算：当前默认随模型上下文窗口的 1% 伸缩，预算不足时先删较少使用技能的说明，仍保留名称。这和“已经激活的正文如何保留”是两个不同预算。[Skill descriptions are cut short](https://code.claude.com/docs/en/skills#skill-descriptions-are-cut-short)

可借鉴：显式激活、按实际渲染结果去重、最近使用优先、压缩后有界重新附加。不要将其理解为所有 Skill 永久固定在系统提示中。

## 3. Codex / ChatGPT：明确区分目录、隐式选择与显式注入

两者公开说明均采用按需加载。Codex 的初始目录默认最多占模型上下文窗口的 2%；窗口未知时使用 8,000 字符上限。先缩短说明，大量技能时也可能省略部分目录项并告警；`skills.max_context_tokens` 可调整预算，最高 10,000 tokens。此预算只控制目录，不是技能正文上限。Codex 还可在 `agents/openai.yaml` 中禁用隐式调用，而保留显式使用。[Build skills](https://learn.chatgpt.com/docs/build-skills)

显式调用有宿主级通道：Codex App Server 推荐在 `turn/start` 中传入结构化 `skill` 输入项，带上名称和路径，由服务端注入全文。仅在普通文本中写 `$name` 时，仍需模型定位文件。`skills/list`、`forceReload` 和 `skills/changed` 则负责目录查询与失效通知。[App Server：Skills](https://learn.chatgpt.com/docs/app-server#skills)

ChatGPT 文档确认 `@` 选择技能与隐式匹配，但本次公开资料没有说明其压缩后的逐技能保留算法；Codex 本次所查官方页面也没有给出与 Claude Code 同等具体的正文重挂配额。这里保留证据边界，不根据当前聊天中的行为反推所有产品与版本。[Build skills](https://learn.chatgpt.com/docs/build-skills)

可借鉴：为目录设置模型上下文预算；用户明确选择时走结构化激活入口。不要把显式选择完全交给模型猜测。

## 4. Hermes：专用读取工具、内容去重与正文丢失标记

Hermes 明确分三层：目录、`skill_view(name)` 正文、`skill_view(name, path)` 参考文件。当前会话目录保持稳定以利用提示缓存；会话中新增或移除技能时，通过后续消息发送差异通知，压缩时再更新系统提示。[Skills System](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills#progressive-disclosure)、[目录差异实现](https://github.com/NousResearch/hermes-agent/blob/466591fe65d0257c96083df16fcd39636032304c/agent/skills_index_delta.py)

重复读取按 task、实际技能标识、资源路径与结果哈希判断。相同结果返回简短提示；压缩或工具结果裁剪删除正文时清除缓存，保证随后重读能取得完整内容，而不是仍然被判为已加载。[读取去重实现](https://github.com/NousResearch/hermes-agent/blob/466591fe65d0257c96083df16fcd39636032304c/tools/skills_tool_dedup.py)

压缩器优先保护近期加载或近期仍引用的技能，但强压力降级仍可能移除正文。移除时生成 `SKILL_PRUNED` 标记，包含准确的重读调用；标记会在摘要后由程序补回，避免摘要模型漏掉。待办恢复路径还会附上重读提醒。这是“保留丢失事实与恢复方法”，不等于自动恢复所有全文，也不等于程序强制保证下一步动作前已重读。[压缩器](https://github.com/NousResearch/hermes-agent/blob/466591fe65d0257c96083df16fcd39636032304c/agent/context_compressor.py)、[待办与技能保留测试](https://github.com/NousResearch/hermes-agent/blob/466591fe65d0257c96083df16fcd39636032304c/tests/agent/test_skill_todo_retention_parity.py)

可借鉴：正文移除必须可见；去重缓存必须随模型可见上下文失效；恢复待办时也要保留指导这些待办的技能恢复信息。

## 5. Pi：普通文件读取与显式命令展开

Pi 将可自动选择技能的名称、说明、路径渲染到系统提示。隐式使用时，模型通过 `read` 等现有工具读文件；`disable-model-invocation` 隐藏自动发现目录项，但显式命令仍可使用。[Skills 文档](https://github.com/earendil-works/pi/blob/7d073328e44337d3292a7db9b0f0308f679c5e97/packages/coding-agent/docs/skills.md)、[目录渲染实现](https://github.com/earendil-works/pi/blob/7d073328e44337d3292a7db9b0f0308f679c5e97/packages/coding-agent/src/core/skills.ts)

`/skill:name` 是宿主处理的输入展开：读取文件、去掉 frontmatter，将正文与目录位置包进技能块，再附加用户参数。它无需等待模型自行调用读取工具。[AgentSession._expandSkillCommand](https://github.com/earendil-works/pi/blob/7d073328e44337d3292a7db9b0f0308f679c5e97/packages/coding-agent/src/core/agent-session.ts)

核对的默认压缩路径生成通用摘要、保留近期消息，并记录读写过的文件路径；没有看到 Claude Code 式的逐 Skill 正文重新附加，或 Hermes 式的专属正文丢失标记。已读取文件路径的保留不代表其全文仍然可见。扩展可以定制压缩行为，本结论限于所核对默认路径。[默认压缩实现](https://github.com/earendil-works/pi/blob/7d073328e44337d3292a7db9b0f0308f679c5e97/packages/coding-agent/src/core/compaction/compaction.ts)、[压缩与扩展说明](https://github.com/earendil-works/pi/blob/7d073328e44337d3292a7db9b0f0308f679c5e97/packages/coding-agent/docs/compaction.md)

可借鉴：Skill 不必自带新的执行器；普通读取工具也能完成渐进披露。但这不能自动解决压缩后的正文存续问题。

## 6. 对本项目的判断与建议

以下是结合本项目的设计建议，不是上述产品共同规定。

当前实现已经具备目录、按需正文、按需资源与事件快照。快照使宿主能恢复相同版本的正文，但不代表这份正文已经送入模型，或在压缩后仍然存在。通用结果分页也只解决单次交付大小，不解决 Skill 指令的长期保留。

建议下一阶段按以下顺序补齐：

1. **分开记录发现状态与模型可见状态。** 记录技能标识、版本哈希、显式/隐式来源、正文交付事件，以及当前是完整可见、部分可见还是已移除。不要只记录一个“曾加载名称集合”。
2. **增加显式激活入口。** 用户选择技能时，由宿主装载固定版本正文，再开始模型推理；自然语言是否相关仍由模型判断。
3. **目录预算与正文保留预算分开。** 目录超预算时缩短说明或降为名称，并记录遗漏；正文按最近使用与任务需要有界保留。具体数值结合本项目模型窗口确定，不照抄厂商常数。
4. **压缩后采用组合策略。** 预算内重新附加仍需使用的正文；放不下的条目标明已移除并保留重读方法。部分保留不能标为完整装载。参考文件独立处理，不随正文无限保留。
5. **去重依赖当前实际可见性。** 只有同版本全文仍完整可见时，才返回已加载提示。分页未读完、正文被裁剪或摘要替代时，必须允许再次交付。
6. **围绕压缩边界验证。** 覆盖刚读取就压缩、多技能竞争预算、部分交付、重复调用、同名不同路径、重启恢复、待办存续但指导技能消失等情况。当前已有离线工具链测试，不应当作真实模型选中率证据。

这次调研修正了上一轮讨论中可能过强的表述：自动重挂全文是一种方案，不是所有主流 Agent 的共同机制。适合本项目的方向是小规模、明确的激活状态管理，加上有预算的保留与可恢复的移除；不必先引入大型 Skill 调度框架。
