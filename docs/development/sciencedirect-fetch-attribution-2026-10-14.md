# ScienceDirect 抓取失败归因（2026-10-14）

## 结论与处理决定

**后续更新：用户要求继续明确归因，已完成 Exa 分页、导航遗漏及字符限制对照。**
当前目录及第二页现可经 Exa 获取；另证实上游提取遗漏导航及只返回部分正文，不能把全部获取问题统称为网站问题。
以下是本轮早先结论，最新结论及仍未确认部分见[进一步对照记录](D:/my-agent/docs/development/sciencedirect-exa-boundary-2026-10-14.md)。

**已确认目标站点的访问限制；没有发现本地工具把有效分类目录截掉的证据。**
同时确认一项工具错误交付缺陷，已经修复：浏览器内部连接错误页曾被当作成功结果返回。

按用户本轮明确的边界，本题暂列为**外部访问阻塞，暂停修复／解题重跑**。
这不表示题目有误、已经通过、全部替代来源已穷尽，原始评分不改。
第三方抓取失败的内部原因仍未证实，不将它们全部归为原网站错误。

此前工作偏向寻找替代书目、恢复完整计数，超出了本次排查的核心。
后续以“确认失败边界 → 修复已证实工具缺陷 → 验证边界行为”为闭环，不以必须拿齐本题数据为停止条件。

## 现象、原因、证据和处理

| 链路／现象 | 已确认原因及边界 | 处理 |
| --- | --- | --- |
| ScienceDirect RW 目录抓不到 | 今天独立 HTTP 请求返回 403，832805 字节、未截断；同一响应重放到项目 adapter，状态与正文一致；生产工具正确报 access_denied。原始事件 637 也是 403，事件 654 是 CAPTCHA 页面，672 有失败截图 | 网站拒绝当前匿名访问，不是解析器丢了正常目录。暂跳过，不绕过验证 |
| 同属出版商的公开图书页 | 独立请求 HTTP 200、348582 字节、未截断；重放工具完整保留原始 HTML | 对照说明不是工具普遍无法联网或读取网页 |
| Exa 抽取目录只有部分列表 | 原始事件 992 的内容为 7407 字符，未触发当时 1000000 字符限制，next_offset_chars=null；与后来保存的 Exa 原始 text 完全相同，现 adapter 重放也原样保留 | 部分内容在上游提取／页面范围内已经如此，不是本地截断。不能承诺第三方提取覆盖完整网站 |
| Exa 后续页面及分类请求失败 | 原始轨迹存在格式正常的 page=2 请求失败，也存在模型生成的多次转义 URL。10/13 对原目录的原始 Exa 响应是 API HTTP 200、逐 URL CRAWL_UNKNOWN_ERROR，results 为空 | 可确定该次失败在远端逐 URL 抓取边界，不是本地吞正文。无法仅据此判定 Exa 缺陷、原站风控或快照不存在；不把 provider 报告的 500 冒称原站 500 |
| 浏览器连接错误也显示成功 | 原始事件 881 的最终 URL 为 chrome-error://chromewebdata/，页面是 ERR_CONNECTION_RESET，但 browser_render 返回正常结果；当前代码仍可复现同一问题 | **明确工具缺陷，本轮修复并用原现场重放验证**；底层网络为什么被重置仍未确认 |
| 档案服务调用失败 | 原运行 7 次 archive 调用失败；此前独立请求在 TCP 阶段超时；10/13 后续已恢复，相关目录查询可正常返回 | 属于曾发生的外部连接阻塞，不能继续宣称服务现在不可用，也不能认定查询／解析器有错 |

## “拿不到完整数据”到底是哪一层

1. **来源／远端抓取失败**：403、验证页、连接重置、Exa 逐 URL error；此时没有取得目标资料。
2. **源网页自身分页或提取范围有限**：收到的正文已经只包含部分目录，需要其它源页面；不能把它当作本地分页。
3. **本地工具交付分页**：完整结果保存在 blob，首屏带 result_ref／next_cursor。这不等于抓取不完整。

原始事件逐项核对显示：Agent 做过 3 次 tool_result_search，针对的是 Scribd 结果；没有 tool_result_read。
7407 字符的 Exa 结果未被本地展示截断，**不存在通过本地续读就能补回其余目录的证据**。
大结果对应的本地 blob 已做 SHA256 校验，保留了原始交付内容。
原始网页 403 响应曾被 max_bytes 截短，但它本来就是拒绝访问页面；放大上限不会变成有效分类目录。

## 工具修复及验证

- `BrowserRenderTool` 发现最终页面不是 HTTP(S)，不再把 Chromium／Edge 内部错误页或 about:blank 当作网站文档交付，改报固定 connection_failed。
- 工具说明强调：HTTP(S) DOM 渲染成功也不证明内容可用，仍需检查是否验证页；不靠网页含有 captcha 等关键词武断判错。
- 用原始事件 881 的完整 URL 和 HTML 重放：修复前对应原现场是成功交付，修复后经过真实 executor 报 connection_failed，不再产出成功来源。
- 浏览器、可读网页、外部工具及结果预览相关 **31 项测试通过，7.97 秒**；Ruff 通过，变更生产文件 Pyright 0 错误／0 警告。
- 前一轮已修的服务身份、Exa 错误类别、归档捕获状态、历史来源提示仍保留；这些只改善反馈，不能声称修好了网站拒绝访问。

本轮只新增 2 次公开 HTTP 请求；没有新增远端 Exa 请求、LLM 调用或 GAIA 重跑，没有改 DNS／代理或使用用户登录态。
另有两次本地查看命令因 Windows 默认 GBK 编解码失败；结构化核验脚本使用 UTF-8／JSON bytes，完整对照正常完成；不是网络抓取失败。

## 核验入口

现场目录：`D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-fetch-attribution-v1/`。

- `original-tool-boundaries.json`：原始 tool.completed／tool.failed 事件索引、参数、截断字段和 blob 路径；不含模型私有推理。
- `event-637-web_fetch.json`、`event-654-browser_render.json`、`event-881-browser_render.json`、`event-992-exa_contents.json`：关键原始工具结果副本。
- `report.json`、`sd_rw.json/.body`、`publisher_control.json/.body`：本轮独立 HTTP 状态、原始响应、连接事件与哈希。
- `same-response-replay.json`：原站响应 → 项目 adapter → 工具，以及 Exa 原始 text／浏览器错误页的对照结果。
- `browser-fix-tests.xml`：31 项相关验证。

原始 events.db 与 blob 未修改。代码及其他任务的工作区修改均未提交或推送。
