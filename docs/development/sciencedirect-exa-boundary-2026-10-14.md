# ScienceDirect 抓取归因补充：分页、Exa 提取与历史地址

## 最新结论

后续已完成 Agent 层可复现缺口修复、真实模型可控任务及生产 Exa 选项验收。
最新工程判断见[Agent 缺陷归因与修复验收](D:/my-agent/docs/development/sciencedirect-agent-defect-closure-2026-10-14.md)。
本页保留上游抓取对照事实，不代表 Agent 修复仍需等待服务内部日志。

**不能将本题所有获取问题统称为网站限制。** 本轮不求题目答案，只继续核查尚不明确的失败边界。

1. 本机直接访问原目录的 403／CAPTCHA 已证实，但 **Exa 目前能读取当前目录及其第二页**。
2. “总数 234、正文 100 项”不是本地只交付 100 项：这 100 项已在 Exa 原始响应里。
   同站点真实历史 HTML 明确每页 100 项；当前第一页和第二页也各返回不同的 100 项。
3. **Exa 提取会遗漏导航信息，也确实存在不完整正文返回**，不能把它当作完整原始网页下载器。
4. 格式正常的历史第二页地址在 Exa 返回 CRAWL_NOT_FOUND／provider 404。
   尚不能进一步断言 Wayback 没保存过页面，或 Exa 自身实现出错。

因此，之前“按外部访问阻塞暂跳过”的处理只适用于暂缓整题重跑，**不是所有抓取根因均已查清**。

## 有什么新证据

| 对照 | 实际结果 | 能确定的原因／不能确定的原因 |
| --- | --- | --- |
| Exa 读取当前 RW 原目录 | success/crawled，7594 字符，页面写 Showing 332 books，正文 100 个 Reference works 标签 | 当前可通过 Exa 读取，不能继续声称所有链路都被原站拒绝；不是 332 个条目都已取得 |
| Exa 读取当前格式正常的第二页 | success/crawled，7285 字符，100 项；标题 Page 2，首尾条目与第一页不同 | 当前源站分页读取可行，不是工具完全不能请求第二页 |
| 旧归档形式第一页 | success/crawled，7407 字符，Showing 234 books，正文恰好 100 项；与原运行事件 992 完全相同 | 本地没有丢掉额外 134 项；实际快照捕获时间仍未核验 |
| 已取得原始 HTML 的 Arquivo 历史目录 | 源 HTML 的状态写 page-size=100、publications.data 长度 100，并有 rel=next 链接；Exa 返回 8262 字符，没有该下一页链接 | 源页面本身分页；提取文本没有完整保留源导航。该目录未筛选 RW，不能拿它的总数代替题目计数 |
| 旧归档形式第二页（原运行参数格式正常的请求） | Exa API HTTP 200，逐 URL CRAWL_NOT_FOUND、httpStatusCode=404，结果为空 | 失败在远端该 URL 的抓取边界，不是本地解析掉了正文；provider 404 不冒称直接核实的 Wayback HTTP 404 |
| 对第一页开启 includeHtmlTags、links=40，并刷新 | 得到 9616 字符、100 项的 HTML 片段和前 40 个书目相对链接；没有捕获时间或下一页信息 | 保留标签不等于拿到原始整页 HTML；40 个链接有请求数量限制，不能据此证明其它导航不存在 |
| Exa 读取已能直接完整访问的官方公开图书页 | 默认／缓存取到 1000 字符；强制刷新仍 1000 字符；明确 maxCharacters=20000 后仍 1000 字符，并在正文中间结束 | 不完整结果来自上游提取边界，不是本地切片，也不是简单加大这次字符参数就能解决；具体服务内部原因未知 |
| 对上述公开页的直接 HTML 可读预览 | 本地从完整 348582 字节 HTML 产生的预览达到 16000 字符并仍有剩余，含学科目录和 2022 backlist 链接 | 原网站实际提供了远多于 Exa 返回的内容，不能说缺失内容在网站上不存在 |
| 用 Internet Archive 官方 Availability API 查第一页与第二页捕获 | 两次连接超时，没有得到 HTTP 响应 | 未能独立核实实际快照身份或第二页存在性，不能把超时当作“没有快照” |

另一次强制刷新 Arquivo 内容的 Exa 调用返回 CRAWL_LIVECRAWL_TIMEOUT／504。
基线已成功提取同一个 URL，因此这次超时不是“地址恒定无效”的证据，也不是本地执行超时。

## 为什么之前不断换 URL 仍失败

原轨迹没有取得明确的历史捕获身份；提取文本也没提供可用的下一页入口。
模型随后尝试猜日期、猜分类参数和多次转义。有些转义改变了 URL 的实际含义，属于调用策略问题；
**但格式正确的历史第二页请求也失败了**，不能将全部失败归于模型编码错误。
项目 adapter 按输入 URL 发送 JSON，不会自动把正常参数改成那些多次转义的形式。

这是三种问题叠加：源站／网络访问条件、第三方提取覆盖限制、模型在缺少可验证入口时的试探。
不能靠提高本地结果上限或要求模型继续本地分页读取解决所有问题。

## 本轮修复与验证

只做已经有证据支持的通用反馈改动，不猜服务内部实现，不为原题写特判：

- 识别真实出现的 CRAWL_NOT_FOUND，明确提示核对原 URL 和档案捕获元数据；不声称所有快照不存在，不引导无限转义重试。
- Exa 工具说明和结果提示补充：提取可能遗漏导航、下一页和筛选入口；本地结果续读不能恢复尚未抓取的源站页面。
- 保留既有“覆盖未核验、历史捕获时间未核验”的状态；不因为调用 success 就宣称全文／目录完整。
- 8 项真实逐 URL 响应经生产 adapter／工具重放：7 项成功内容全部逐字保留，1 项失败明确呈现 CRAWL_NOT_FOUND。
- 反馈、Exa 完整保存、安全错误和错误正文分页相关 **54 项测试通过，10.03 秒**；Ruff 通过，变更生产文件 Pyright 0 错误／0 警告。

本轮没有加新的默认抓取限制，也没有简单把 maxCharacters=20000 写成生产配置——该参数的诊断对照没有改善问题。
没有为了这道题追加自动全站爬虫、无依据重试或强制 URL 改写。

## 还有哪部分不能自行证实

- 旧 Exa CRAWL_UNKNOWN_ERROR／500 的内部根因：旧运行没有服务侧抓取追踪，本轮原 URL 已成功，不能反推当时具体是风控、暂时错误还是提取服务故障。
- 旧归档第二页 404 的内部原因与第一页真实捕获时间：官方 Availability API 在本机连接超时；Exa 响应只回显输入 URL，没有提供可验证的解析后快照身份。
  又用独立浏览检索工具打开同两条 Availability URL，均报告不可访问；这不是档案服务返回“无快照”的 JSON，不能用作不存在的证据。
- 官方公开页提取只有 1000 字符的内部原因：已经定位到 Exa 一侧并完成刷新／字符参数对照，但服务内部日志不可见。

如要继续追到上述服务内部根因，需要 Exa 服务方依据本轮 requestId 排查，或在正常可访问档案 API 的环境做快照元数据对照。
本轮没有擅自联系第三方、修改代理／DNS、读取用户登录态或绕过验证码。

## 现场入口

`D:/my-agent/workspace/public-benchmarks/gaia/20261014-exa-boundary-v1/`：

- `baseline/report.json`、`baseline/response.json`：5 个 URL 的原始请求形状、逐 URL 状态及正文。
- `enriched/report.json`、`enriched/response.json`：HTML 标签／链接提取对照；保留一次远端超时。
- `fresh/report.json`、`fresh/response.json`：当前第二页与公开页的强制刷新对照。
- `budget_control/report.json`、`budget_control/response.json`：20000 字符参数仍只取得 1000 字符的对照。
- `offline-analysis.json`：源 HTML 哈希、每页条数、下一页链接、提取结果统计。
- `availability/report.json`：官方档案元数据查询的连接事件，原始失败未删除。
- `production-replay.json`：生产 adapter／工具重放结果与源码哈希。
- `feedback-tests.xml`：54 项相关测试。

Exa requestId：baseline=`d12861f7e97386ab05c6287b1bf3b7ee`；enriched=`ce9ee044a1578bc1a061cb9f308f2463`；
fresh=`e35bb1bc76b9a9f6d077bc8be6986880`；budget_control=`e6aedb1bf0c849f8573cfe82d3dc10e8`。

共 4 次 Exa HTTP 请求，包含 10 次 URL 处理（有对照重复），返回的费用估计合计 0.008 美元，不是账单结论；
另有 2 次档案 Availability 请求失败。未调用解题 LLM、未重跑 GAIA、未改评分、未提交／推送混合工作区。
一次临时本地查看命令因 shell 引号失败，改由保存的分析脚本完成，不是抓取错误。

规则参考：[Exa Contents](https://exa.ai/docs/reference/get-contents)、
[Internet Archive Availability API](https://archive.org/help/wayback_api.php)。
