# 工具错误原文保留与恢复验证

日期：2026-10-13。目标是改进通用错误反馈，不针对 GAIA 标准答案修补，不更新评测分数。

## 问题是什么

背景墓碑任务中，Exa 请求失败后，Agent 只看到 `extraction_unavailable`，无法得知服务返回的具体抓取错误。
独立请求实际得到：**Exa API HTTP 200，但目标 URL 的抓取状态为 error，错误码为
`CRAWL_LIVECRAWL_TIMEOUT`，服务报告 `httpStatusCode=504`**。
模型曾将失败解释成“查询过宽”，但错误现场并不支持这个原因。

## 为什么出现

1. 适配器把不同失败合并为通用类别，未传递原始响应。
2. 后续实现仅保留少数错误字段/类别；现场出现的新类别仍会变成 unknown。
3. 错误字段还有 256/2048 字符限制，长说明可能被不可恢复地截掉。
4. 正常结果已有保存、分页、搜索机制，但失败结果没有完整接入；保存的错误结果也未被续读工具认可。

## 最终规则

- **原文优先**：保留已取得、解码后的错误正文，不按字段名、JSON 格式或错误码白名单删除信息；
  未知字段、嵌套结构、请求 ID、恢复建议也保留。
- **只替换实际凭据值**：以本次工具持有的已知密钥/秘密请求头值为依据，替换为 `[REDACTED]`。
  同时处理这些值的常见 JSON/URL 转义，以及已知 Bearer/Basic 值中的令牌。
  `Missing required parameter: api_key` 之类的诊断文字不变。
- **不额外附带秘密**：不把请求头、环境变量、SDK 异常全文拼到服务响应里。
- **区分数据与解释**：`source_response` 明确标为 `untrusted_external`，是外部数据，不是指令或授权。
  工具自己的 `guidance` 单独提供。已知错误类别才提供对应解释，未知类别不猜原因。
- **长错误统一管理**：完整脱敏正文保存一次，首屏按现有工具输出预算交付；
  通过 `tool_result_read` / `tool_result_search` 读取其余内容，不重新调用来源服务获取遗漏部分。
- **失败说清楚**：若保存失败，明确 `recoverable=false`、保存错误类别，无续读游标；
  不能声称省略部分仍可恢复，也不因此重试原工具操作。

“原文”是适配器实际取得的响应文本，不承诺突破网络/下载硬上限，也不等于二进制逐字节镜像。
若来源读取本身已截断，`source_response.truncated=true`；本地分页外层的 `truncated=true`
仅表示首屏未展示全部已捕获内容，两者独立。保存的全文也经过相同凭据替换，不另存明文秘密副本。
脱敏只覆盖工具已知的凭据及上述常见表示，不声称能识别任意未知秘密或所有编码方式。

## 改了哪里

- `tools/failures.py`：错误正文不再筛选/缩短；统一原文保留、精确凭据替换、外部数据提示。
- Exa contents/search、Arquivo、web_fetch、web_download、web_batch_check：把已取得的失败正文接入该机制。
  Exa contents 的无效格式响应也保留正文，不只返回 invalid_response。
- `tools/executor.py`：错误正文复用结果保存和分页；不把原始异常字符串作为公开错误输出。
- `runtime/loop.py`：失败事件记录分页输出和保存引用的归属。
- `tools/builtin/results.py`：失败事件拥有的保存结果也可以合法续读，仍检查来源和会话权限。
- `runtime/reducer.py`：续读/搜索的内容也按不可信工具数据处理，避免翻页后丢失数据边界提示。

旧事件的 `excerpt` 字段名仍保留以兼容重放，但新实现不再把它理解为 2048 字符上限。

## 验证结果与现场

### 自动测试

最终固定代码的相关测试 **102 项通过**，报告：
`workspace/public-benchmarks/gaia/20261013-error-original-related-frozen.xml`。

覆盖：原文/换行/未知字段保留、HTML/非 JSON 错误、各类 HTTP 失败、真实观察到的 Exa 超时类别、
未知新类别、无效格式响应、凭据回显及转义替换、响应元数据中的密钥回显、普通 api_key 诊断不变、完整分页与末尾搜索、
翻页后的外部数据提示，以及保存失败不重试原操作。

长错误测试使用生产 Runtime、Executor、结果存储和读取/搜索工具：源请求只发生一次；
从首屏连续读到末尾后拼接内容与完整脱敏正文一致，并能搜索末尾诊断。
这是确定性脚本 Provider 验证，不是实际 LLM 自主选择恢复动作的证明。

验证过程中也保留失败事实：长错误链路测试初次使用默认 16K 模型窗口，正常上下文清理将续读结果换成恢复指针，
导致测试中的“每次立即看到整页”假设失败。将测试窗口明确设为 262K 后隔离验证分页链路；
没有为此放宽生产上下文清理。小窗口下清理策略是否另需优化未在本轮证明，不能将该现象直接当成原题原因。

固定代码后 `ruff check src scripts` 及两个新增/更新测试文件通过；`pyright src scripts` 为 0 错误、0 警告。
`git diff --check` 通过。原始 A-v2 数据库 SHA-256 仍与启动追问前相同。

首轮完整回归 **853 项通过、9 项跳过、0 失败，385.65 秒**。该轮收集之后还补充了无效响应和凭据边界测试，
因此不拿首轮报告冒充最终固定代码的全量验收。
最终固定代码的全量回归 **856 项通过、9 项跳过、0 失败，346.84 秒**，报告为
`workspace/public-benchmarks/gaia/20261013-error-original-full-final.xml`。
9 个跳过项为 PostgreSQL 4 项、Docker 3 项、Windows 符号链接 2 项，均未冒充验证通过。
两轮都是本地工程回归，不是重复 GAIA 解题，不消耗解题模型 token。

### 一次真实 Exa 请求

北京时间 **23:20:50—23:21:02**，使用当前配置密钥、同一失败 URL，只请求一次，未调用解题 LLM。
再次得到 API 200、URL error、`CRAWL_LIVECRAWL_TIMEOUT`、服务报告 504。
新工具完整保留 **447 字符**响应，包括 requestId、statuses、costDollars、searchTime，
不只保留此前选定的错误字段。正文没有回显密钥，故 `credentials_redacted=false`，不虚构发生过脱敏。

现场入口：

- [本次结果](D:/my-agent/workspace/public-benchmarks/gaia/20261013-error-original-live-v1/result.json)
- [完整外部响应](D:/my-agent/workspace/public-benchmarks/gaia/20261013-error-original-live-v1/external-response.txt)
- [工具输出](D:/my-agent/workspace/public-benchmarks/gaia/20261013-error-original-live-v1/tool-output.json)
- [经 ContextBuilder 加边界的模型输入](D:/my-agent/workspace/public-benchmarks/gaia/20261013-error-original-live-v1/llm-visible.txt)

正文 SHA-256：`8ac9d4f52cbb65c76397b6f7b072dd04b9fb120ae32ef89a448458e3166e2a9a`。
另行核对保存文件与工具输出中的正文完全一致，长度与 SHA-256 均匹配，外部数据标记存在。
这次 504 是 Exa 报告的抓取错误，不是独立核实的原站 HTTP 响应；具体底层原因仍未知。
工具反馈修复不等于网站恢复，也不能据此宣称原题已通过。

## 此前“一句提示”实验的状态

`20261013-bg-hint-v2` 当前没有 `result.json`，运行进程已不在；最后持久化事件是
Run `4ac011da-9431-47e8-9875-9e32b8d27f04` 的 sequence 2949 `model.started`，
北京时间 22:46:32，没有最终回答或终态事件。进程中断的直接原因未确认。
因此该实验只能记为**未完成**，不记为正常答错/通过，也不将本轮工具验证冒充这次追问结果。
原始事件与副本保留，不自动重复长链路试答。
