# Hermes 和 OpenClaw 的工具结果保留情况

2026-12-17，上海时间约 17:39 复核。取上游 main 分支，[Hermes c2f4dd9](https://github.com/NousResearch/hermes-agent/commit/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717) 和 [OpenClaw 8391e3a](https://github.com/openclaw/openclaw/commit/8391e3aa5a86f625db9223cc573c5069e799dd81)。检查过程中 OpenClaw 有更新，重新下载核对了新版涉及测试的 13 个文件，SHA-256 全部与测试副本一致。[版本清单](pins.json) · [实验结果](results.json)

## 如何理解结果

两个项目在特定路径上都出现了两种现象。一种是具体报错被缩成统一提示，另一种是已经获取的内容先被裁掉，无法通过这次工具调用返回的引用补读。**普通长网页恰好是反例**，两个项目都给 25 万字符的模拟网页保留了可读副本。

本次追踪的是该次工具结果、工具返回的原文引用和相关缓存。重新请求服务、查外部服务日志、查看可能存在的网络抓包都不算从原结果补读。没有证明机器上绝对没有其他副本。硬性容量上限是合理的资源约束，只有在获取范围内仍不可回查，或者提示与实际可恢复范围不一致时，才适合作为信息保真度的反例。

## Hermes

| 编号 | 测试与现象 | 定位及适用范围 |
|---|---|---|
| H1 | 同一 HTTP 400，响应正文分别为地区无效、没有提供查询词。Brave Free 和 SearXNG 各自返回两份相同的失败结果，只剩服务名与状态码 | [公共错误处理](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/plugins/web/_common.py#L216-L235) · [Brave Free](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/plugins/web/brave_free/provider.py#L27-L38) · [SearXNG](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/plugins/web/searxng/provider.py#L24-L36)。两条适配路径共用同一实现。额外搜索服务可以接手请求，但[接手时](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/web_tools_rescue.py#L98-L123)拿到的已是提炼后的失败信息 |
| H2 | 合成两份 MCP 调用失败响应。文字都为 Invalid input，区别只在 structuredContent 中的 reason。两次结果完全相同 | [错误分支](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/mcp/handlers.py#L664-L695) 在读取结构化字段之前返回。[错误文字拼接](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/mcp/handlers.py#L557-L562)只读文字块和内嵌资源文字。若服务同时在文字里提供原因，短错误可区分 |
| H3 | MCP 文字错误前置 9,100 个相同字符，末尾原因不同。工具返回完全相同，前 2,048 字符后有裁剪标记。单独调用顶层 JSON error 的裁剪也得到同样现象 | [注册表](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/registry.py#L49-L80) · [调度入口](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/registry.py#L999-L1041) · [tool_error](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/registry.py#L1165-L1169)。调试前缀上限为 8,192 字符，未覆盖本例尾部。范围限于该函数处理的错误文本 |
| H4 | 单一 MCP 纯文本块共 210 万字符，标记在偏移 850,000 处。处理器输出保留前 80 万、后 120 万字符和裁剪说明，未包含标记。25 万字符对照保留 | [限制](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/mcp/schema.py#L487-L494) · [按比例裁剪](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/results.py#L221-L245) · [返回位置](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/mcp/handlers.py#L564-L594)。不含额外结构化副本的本例在处理器返回前已丢失中间区间。之后[通用持久化](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/agent/tool_executor.py#L1149-L1161)只能保存收到的内容 |
| H5 | web_extract 收到 210 万个已提取的纯文本字符，标记在偏移 2,050,000 处。默认首尾预览没有标记，分页文件只保存前 200 万字符，另一个复用缓存拒绝超限内容。预览仍称文件完整，文件内会注明不完整 | [预览和文件](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/web_tools_truncate.py#L59-L127) · [缓存](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/web_result_cache.py#L313-L339) · [工具返回](https://github.com/NousResearch/hermes-agent/blob/c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717/tools/web_tools.py#L449-L463)。用 25 万字符对照，分页文件和复用缓存均保留完整正文。不要把正常首屏限制误报为丢失 |

## OpenClaw

| 编号 | 测试与现象 | 定位及适用范围 |
|---|---|---|
| O1 | ClawRouter 搜索的两个 HTTP 400 原因不同，抛出的异常完全一样。非成功分支没有读取错误正文 | [ClawRouter](https://github.com/openclaw/openclaw/blob/8391e3aa5a86f625db9223cc573c5069e799dd81/extensions/clawrouter/web-search-runtime.ts#L125-L141)。仅适用于此搜索提供方，其他搜索服务有不同的错误解析 |
| O2 | web_fetch 没有可用备用结果时，短 400 错误可区分。在不同原因前加 4,100 个相同字符后，两种错误变成相同的模型可见内容 | [失败分支](https://github.com/openclaw/openclaw/blob/8391e3aa5a86f625db9223cc573c5069e799dd81/src/agents/tools/web-fetch.ts#L680-L708) · [常量](https://github.com/openclaw/openclaw/blob/8391e3aa5a86f625db9223cc573c5069e799dd81/src/agents/tools/web-fetch.ts#L88-L99)。先读最多 64,000 字节，错误内容上限为 4,000 个 UTF-16 单元，包裹提示还占空间。这条分支抛错，不经过正常正文保存。若有可用备用结果，则可以直接返回备用结果 |
| O3 | ClawRouter 下的 Tavily 搜索返回 4,500 字符的 content，4,200 处的唯一标记消失。经过公共结果处理，未带 truncated 标志 | [摘要字段](https://github.com/openclaw/openclaw/blob/8391e3aa5a86f625db9223cc573c5069e799dd81/extensions/clawrouter/web-search-runtime.ts#L182-L209)先裁为 4,000，再交[公共处理](https://github.com/openclaw/openclaw/blob/8391e3aa5a86f625db9223cc573c5069e799dd81/src/agents/tools/web-search-output.ts#L237-L318)。这个路径定义的是摘要字段，不能引申为所有网页内容都缺失 |
| O4 | 直接给公共搜索处理器输入 21,000 个字符的 content，偏移 20,500 处标记消失，返回 truncated=true。另测只有 error 的对象，第 2,500 处错误原因消失 | [错误处理](https://github.com/openclaw/openclaw/blob/8391e3aa5a86f625db9223cc573c5069e799dd81/src/agents/tools/web-search-output.ts#L212-L235) · [答案处理](https://github.com/openclaw/openclaw/blob/8391e3aa5a86f625db9223cc573c5069e799dd81/src/agents/tools/web-search-output.ts#L320-L340) · [工具返回](https://github.com/openclaw/openclaw/blob/8391e3aa5a86f625db9223cc573c5069e799dd81/src/agents/tools/web-search.ts#L139-L155)。答案与引用共享 20,000 的预算。这里验证通用输出对象没有全文引用，未穷尽独立提供方的缓存 |
| O5 | 成功网页的 25 万字符对照，保存文件含中间标记。将 210 万字符送入保存分支，文件只含前 200 万，明确标注不完整 | [保存逻辑](https://github.com/openclaw/openclaw/blob/8391e3aa5a86f625db9223cc573c5069e799dd81/src/agents/tools/web-fetch.ts#L362-L421)。210 万字符超出直接抓取默认 750,000 字节的采集限额，测试从接收已获取正文开始，适用于上游提供较大内容或已调高采集上限的情况 |

## 对本项目的反向检查

对相同的两份模拟 400，当前工作区 [SearXNG](../../../src/my_agent/tools/adapters/searxng_search.py#L52) 也只抛出状态码，不能据此宣称胜过 Hermes。当前 [web_fetch](../../../src/my_agent/tools/builtin/web.py#L114) 的异常对象携带两个不同的正文。此前的[本项目对照实验](../agent-decisions-2026-12-17/other-agents/results.json)还验证了成功与失败长文本均能按原调用引用查询。这个结论仅适用于相应的工具与采集条件。

## 复现

在仓库根目录运行以下命令。需要已安装项目依赖的 Python 和 Node 22.19。首次缺少文件时，脚本只下载清单中锁定版本的公开源码并校验哈希。

```powershell
.\.venv\Scripts\python.exe -X utf8 docs/research/tool-results-hermes-openclaw-2026-12-17/check.py
```

[Python 测试](check.py) 从上游提取函数与常量，外部响应使用 httpx 模拟，Hermes 网页副本用临时文件，缓存目录和索引由本地夹具代替。MCP 样本为无凭据的 ASCII 文本，使用空的待脱敏值集合等效处理。[Node 测试](check.mjs) 执行固定行号的 TypeScript 分支，模拟 HTTP 文本读取、备用服务、落盘接收器及固定包裹标记，使用上游裁剪和包装函数。所有示例使用 ASCII，故字符与 UTF-16 单元计数一致。没有调用远端模型，未运行完整产品或对真实业务频率和任务成功率作估计。
