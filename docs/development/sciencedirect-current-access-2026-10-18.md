# ScienceDirect 当前访问复测（2026-10-18）

后续对照已确认：**用户现有浏览器同 URL 实际返回 HTTP 200，而 Agent 的新会话仍被拒绝或要求验证。**
本记录的“不能访问”仅指下述 Agent 访问条件，不代表网站对所有浏览器不可用。
详见[浏览器会话差异对照](sciencedirect-browser-comparison-2026-10-18.md)。

## 结论

北京时间 2026-10-18 20:38，本机关闭网络目标限制后，**仍未能直接取得 ScienceDirect 的
Reference Works 目录数据**。首页和原目录的直接请求都是 HTTP 403；生产浏览器工具也显示
`CPE00001` 错误页，不是正常目录。同一出版商的 Elsevier 图书介绍页返回 HTTP 200。

因此，本轮失败不再可能归因于此前只允许 `api.exa.ai` 的域名白名单。
请求到达了网站服务链路，并收到了拒绝内容；具体触发哪条网站风控规则仍未知。
错误页链接包含 `IP+blocked`，但不据此断言唯一原因是 IP、User-Agent 或某个反爬规则。
此次浏览器为新临时 profile、匿名 headless Chrome，不能外推到用户已登录的普通浏览器。

## 测试范围

只验证当前数据访问，不计算分类标准差，不重跑 GAIA，不调用 LLM 或 Exa，不登录、
不操作 CAPTCHA，不改变 TLS/代理/DNS，不修改生产工具实现。

诊断子进程显式加载 Windows 用户级最新配置：

```json
{"network_allowed_domains": ["*"], "allow_private_network_tools": true}
```

使用项目真实 `HttpxWebClient` 访问三个页面，再将同一实际响应经过生产
`WebFetchTool` 和执行器重放，避免为验证错误反馈再次请求网站。
浏览器使用生产 `BrowserInteractTool`，打开原目录、等待 5 秒并截图，不执行点击或表单操作。

## 现场结果

| 访问路径 | 实际结果 | 是否取得所需目录数据 |
| --- | --- | --- |
| `https://www.sciencedirect.com/` 直接读取 | HTTP 403，832805 字节解码 HTML，未截断；1.932 秒 | 否，CPE00001 错误页 |
| `https://www.sciencedirect.com/browse/journals-and-books?contentType=RW` 直接读取 | HTTP 403，832805 字节解码 HTML，未截断；1.592 秒 | 否，CPE00001 错误页 |
| 同一 Reference Works 目录，浏览器加载并截图 | 浏览器动作成功，DOM 833153 字节，未截断；8.399 秒；未记录 HTTP 状态，不冒称 200/403 | 否，截图和可见文本均为 CPE00001 错误页 |
| `https://www.elsevier.com/products/sciencedirect/books` 直接读取（对照） | HTTP 200，348860 字节解码 HTML，未截断；3.547 秒 | 取得官方图书介绍及清单链接，但未下载清单，不证明取得 2022 年历史分类数据 |

这里的字节数按保存的 UTF-8 解码 HTML 计算，不是压缩传输字节数。
浏览器“动作成功”只表示打开网页和截图成功，不代表取得正常数据。

直接请求的执行器反馈是：

```text
[access_denied] HTTP 403. The external service denied access.
Use an accessible authorized source; do not bypass access controls.
```

完整错误 HTML 保留在工具反馈 `source_response`，不是仅剩这条摘要。
浏览器和直接读取的页面均明确显示：

```text
There was a problem providing the content you requested
Please contact our support team for more information and provide the details below.
CPE00001
```

原目录直接请求的参考编号为 `a4c7996009fc281e`；浏览器页面参考编号为 `a4c799661f1efdbb`。
这些是本次新现场，不复用 10 月 14 日的响应来冒充当前结果。

## 人工核验入口

现场目录：
`D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-access-check-v1/`。

- [浏览器截图](D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-access-check-v1/sd_browser.png)
- [原目录直接请求完整可见文本](D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-access-check-v1/sd_reference_works.visible-text.txt)
- [原目录完整解码 HTML](D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-access-check-v1/sd_reference_works.html)
- [原目录完整工具错误反馈](D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-access-check-v1/sd_reference_works.tool-output.json)
- [浏览器完整工具返回](D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-access-check-v1/sd_browser.tool-output.json)
- [Elsevier 对照页完整可见文本](D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-access-check-v1/publisher_control.visible-text.txt)
- [全部结果、时间和 SHA256](D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-access-check-v1/summary.json)
- [生效配置和测试范围](D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-access-check-v1/plan.json)

诊断脚本：`workspace/public-benchmarks/gaia/diagnose_sd_access_20261018.py`。
脚本拒绝覆盖同名结果目录；重复执行时应先使用新的目录名，保留本次原现场。

本轮没有验证 Exa 的当前额度或抽取能力，也没有尝试恢复 2022 历史快照。
正常读取当前介绍页，不等于原题的数据条件已经满足；本轮不改变任何 GAIA 评分。
