# 成功结果的裁剪与压缩后事实失真

2026-12-17 约 21:40（上海）复核上游 HEAD。Hermes 为 `35ee9b9`，OpenClaw 为 `c5e35ae`。OpenClaw 在检查过程中有新提交，复核了所用的 17 个文件，哈希一致。[源码版本与 SHA-256](pins.json) · [实验输出](results.json) · [前一轮错误处理与长文本对照](../README.md)

## 成功返回时已减少的信息

* **Hermes MCP**。模拟成功查询，文字块为 `Query completed`，另有 `structuredContent={rows: ..., verdict: "approved"}`。rows 字符串 25 万字符时，二者均在。改为 210 万时，工具处理器只返回 `{"result":"Query completed"}`，连裁剪说明也没有。原因是[结构化对象超出 200 万字符会转成截过的字符串](https://github.com/NousResearch/hermes-agent/blob/35ee9b9acefe61751292a3fc3383c2a4f710fbce/tools/mcp/handlers.py#L597-L605)，[另有可用文本时字符串又被舍弃](https://github.com/NousResearch/hermes-agent/blob/35ee9b9acefe61751292a3fc3383c2a4f710fbce/tools/mcp/handlers.py#L677-L695)。即使 verdict 位于本可保留的尾部也消失。没有测试其他独立日志。若没有可用文字块，这个丢弃分支不会执行。
* **OpenClaw 搜索**。ClawRouter 的 [Tavily 结果转换](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/extensions/clawrouter/web-search-runtime.ts#L182-L209)将 4,215 字符的 content 截为 4,000，尾部的 `verdict=blocked` 消失，行中只有 URL、标题和摘要。本例省略外部内容安全包装，统计包装前字数。属于单一搜索适配器的摘要上限，不代表网页抓取的存档策略。

## 压缩时由框架生成的事实

* **Hermes 把查询写成更新**。预置 100 条任务，调用 [todo_list 空参数查询](https://github.com/NousResearch/hermes-agent/blob/35ee9b9acefe61751292a3fc3383c2a4f710fbce/tools/todo_tool.py#L213-L231)。读取前后快照一致，版本始终为 1。将返回的 10,499 字符送入[旧工具结果压缩函数](https://github.com/NousResearch/hermes-agent/blob/35ee9b9acefe61751292a3fc3383c2a4f710fbce/agent/context_compressor.py#L3012-L3035)，[固定模板](https://github.com/NousResearch/hermes-agent/blob/35ee9b9acefe61751292a3fc3383c2a4f710fbce/agent/context_compressor.py#L1840-L1846)产生 `[todo] updated task list`。此测试用直接调用名 todo_list，未覆盖桥接调用。实际任务数据未被这次读取修改。
* **OpenClaw 把失败写入列入已修改文件**。构造 write 调用，随后给出 `isError=true` 和 [createErrorToolResult](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/packages/agent-core/src/tool-call-outcome.ts#L240-L255) 生成的 Permission denied，details 为空。[文件操作提取器](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/packages/agent-core/src/harness/compaction/file-operations.ts#L87-L149)仅排除匹配到 `details.changed === false` 的 write/edit。失败样本和成功写入均出现 `<modified-files>report.csv</modified-files>`（省略换行），显式 changed=false 的对照未出现。文件列表来自[压缩准备阶段](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/packages/agent-core/src/harness/compaction/compaction-preparation.ts#L530-L543)，[检查点](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/src/agents/sessions/compaction/checkpoint.ts#L604-L649)保留 modifiedFiles 元数据，预算充足时会附在摘要正文。[分支摘要](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/packages/agent-core/src/harness/compaction/branch-summarization.ts#L248-L254)也会附上列表。实验只构造消息，未操作真实文件。错误文字仍可能从其他上下文纠正这条记录。

## 压缩时选择哪些证据

* **Hermes 终端**。两份成功报告的退出码都为 0，各 1,101 行，最后一行分别为 approved、rejected。[终端摘要函数](https://github.com/NousResearch/hermes-agent/blob/35ee9b9acefe61751292a3fc3383c2a4f710fbce/agent/context_compressor_prune.py#L34-L56)产出相同描述，仅含命令、退出码和行数。实验比较摘要正文，未比较归档路径。实际触发还需满足旧消息、保护窗口和回收量等条件。[主动裁剪](https://github.com/NousResearch/hermes-agent/blob/35ee9b9acefe61751292a3fc3383c2a4f710fbce/agent/context_compressor_prune.py#L243-L275)会先[归档并补上引用，失败则还原该行](https://github.com/NousResearch/hermes-agent/blob/35ee9b9acefe61751292a3fc3383c2a4f710fbce/tools/results.py#L659-L689)。[另一条压缩路径](https://github.com/NousResearch/hermes-agent/blob/35ee9b9acefe61751292a3fc3383c2a4f710fbce/tools/results.py#L692-L703)在没有可用归档后端时可仅留简述。
* **OpenClaw 分支摘要**。两份 5,000 字符的成功日志，末尾同为 `final_verdict=approved`。仅将开头 `issues=0` 改为 `errors=0`，前者保留结论，后者丢失。[规则](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/packages/agent-core/src/harness/compaction/utils.ts#L34-L79)看到前缀含 error 即可能放弃后 600 字符。此样本在最后 2,000 字符没有诊断关键词。测的是[进入分支摘要模型之前的文本](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/packages/agent-core/src/harness/compaction/branch-summarization.ts#L190-L212)，原始对象仍含结论。不能推广到每次自动压缩。
* **OpenClaw 缓存过期裁剪**。仅在[启用 cache-ttl 且提供方等条件满足时](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/src/agents/embedded-agent-runner/run/attempt-setup.ts#L280-L316)运行。[对应规则](https://github.com/openclaw/openclaw/blob/c5e35aef91db99795a2c4ea25c7613eb25e15d58/src/agents/embedded-agent-runner/tool-result-truncation.ts#L151-L284)对 5,015 字符的旧成功结果保留前后各 1,500，去掉中间判定。20 条样本产生足够压力，第一条变为清除占位符。两个样本输入对象都还在。此处测的是模型输入，未观察到直接覆盖原会话的证据。

## 复现与边界

在项目根目录运行，使用 Python 3.13 和 Node 22.19。脚本缺文件时拉取锁定版本并验证校验和。

```powershell
.\.venv\Scripts\python.exe -X utf8 docs/research/tool-results-hermes-openclaw-2026-12-17/success-and-compaction/probe.py
```

[Python](probe.py) 和 [Node](probe.mjs) 读取上游函数片段，用合成数据执行。Python 用空脱敏表、局部模块和直接调用映射。Node 使用新会话的空投影状态，简化了投影缓存、冻结、外部包装及运行时标记判定。对照覆盖选取和替换函数，未运行完整会话、真实摘要模型、远端工具或生产数据库。实验能证明进入下一环节的信息发生了哪些变化，不能单凭这些变化推断最终回答错误、永久删除数据或产品成功率。
