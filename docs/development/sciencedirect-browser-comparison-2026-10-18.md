# ScienceDirect：用户浏览器与 Agent 访问差异（2026-10-18）

## 结论

**目录本身可以正常打开，但访问结果依赖浏览器/会话条件，不能概括成“ScienceDirect 不可访问”。**

用户现有 Codex 内置浏览器得到真实 HTTP 200 和 `Showing 333 books`；同一时段 Agent 的
无状态 HTTP 请求得到 403，新建的普通 Chrome 仍停在人机验证页。
目前证据最支持“已有浏览器会话/网站验证状态与 Agent 新会话不同”，但尚未通过逐项消融
确认是哪一个 Cookie、浏览器特征或网站规则决定了结果。

不是本地白名单，也不是 LLM 不会读数据。还不能确定“把 Cookie 持久化”就必然解决全部问题。

## 对照对象与结果

所有请求都是：
`https://www.sciencedirect.com/browse/journals-and-books?contentType=RW`。

| 路径 | 会话/方式 | 实际结果 |
| --- | --- | --- |
| 用户现有内置浏览器 | Chrome 155，已有会话，`webdriver=false`；存在 `cf_clearance`、`__cf_bm`、`sd_session_id` 等 Cookie | 新开同会话临时页后刷新，实际 HTTP 200、h2；非磁盘缓存、非 Service Worker；显示 333 本、Reference works 已选、共 4 页 |
| Agent `web_fetch` 对应 HTTPX | `my-agent/0.2 web-fetch`，无浏览器 Cookie，不执行 JS，HTTP/1.1 | HTTP 403、CPE00001，未取得目录 |
| HTTPX 请求头对照 | 与成功浏览器相同的 Chrome/155 UA，增加中文 Accept-Language，不复制 Cookie | 仍为 HTTP 403、CPE00001；换 UA/语言不足以解决 |
| Agent `browser_interact`（前一轮真实现场） | Chrome 155，`--headless=new`，每次全新临时 profile | CPE00001 错误页，未取得目录 |
| Agent `browser_render` 新对照 | 普通有界面 Chrome 155，新诊断 profile，不导入用户 Cookie | `Are you a robot?` 验证页，不是正常目录；11.232 秒完成 |
| 同一诊断普通 Chrome 再访问 | 仅复用它自己刚创建的 profile，至少等 25 秒，不操作验证码 | 30.321 秒后仍是验证页，未取得目录 |

浏览器工具没有记录实际 HTTP 状态的两项不补写成 403 或 200。浏览器动作执行成功仅表示
正常取得 DOM，不等于网站给出有效业务数据。

## 成功页面的直接证据

使用只读浏览器诊断，读取用户原页面，并在同一内置浏览器会话新建临时页复核：

```json
{
  "url": "https://www.sciencedirect.com/browse/journals-and-books?contentType=RW",
  "status": 200,
  "protocol": "h2",
  "remoteIPAddress": "203.22.241.11",
  "fromDiskCache": false,
  "fromServiceWorker": false,
  "server": "cloudflare",
  "date": "Sun, 18 Oct 2026 12:42:23 GMT",
  "heading": "Showing 333 books"
}
```

成功页面仍显示 `Sign in` 链接，没有依据把差异说成“用户登录了 ScienceDirect 账号”。
`cf_clearance` 与网站验证状态有关，`__cf_bm` 用于 Cloudflare 的机器人管理；
这与账号登录 Cookie 不是同一概念。参见
[Cloudflare 官方 Cookie 文档](https://developers.cloudflare.com/fundamentals/reference/policies-compliances/cloudflare-cookies/)。
仅凭它们存在，不能证明本次访问只取决于其中一个 Cookie，也不能推断用户曾手动解过验证码。

## Agent 侧的具体差异

- `web_fetch` 每次创建 HTTPX 客户端，默认不复用浏览器会话；普通读取没有网页 Cookie，
  不执行 JavaScript，默认 User-Agent 为 `my-agent/0.2 web-fetch`，`trust_env=false`。
- `browser_interact` 是另一套独立 Chrome，不是用户当前内置浏览器。
  启动参数含 `--headless=new`；每次调用生成随机 profile，结束后清除该临时 profile。
  因此不会自然继承用户会话，自己的跨调用状态也不持续。
- 普通有界面浏览器仍会被要求验证，说明问题不只在“是否 headless”。
  延长本次等待后仍未取得目录，不能把它当成单纯没等页面加载完成。
- 未复制用户 Cookie 到 HTTPX 或其他 profile，未操作验证码，未注入隐藏浏览器特征的脚本。

## 网络因素的证据边界

成功浏览器和两个 HTTPX 对照都连接到了 `203.22.241.11:443`。
本机 DNS 返回 `203.22.241.8/9/10/11`；Windows 用户代理开关为 0，没有显式代理服务器/PAC，
当前诊断进程也没有 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/NO_PROXY 环境变量。
因此没有发现“访问了不同域名/IP”或“明确设置了不同系统代理”的证据。

**站点对端 IP 不等于本机公网出口 IP。** 失败页面报告出口为 `162.128.207.80`，
成功请求的出口未独立测量，因此不能仅凭同一个站点对端就完全排除网络路径/出口差异。
TLS、HTTP 协商和其他浏览器特征也未做逐项隔离，不把它们写成已证实根因。

## 可核验现场

新现场目录：
`D:/my-agent/workspace/public-benchmarks/gaia/20261018-sciencedirect-browser-comparison-v1/`。

- `iab-observation.json`：现场工具结果的非秘密元信息整理，明确标记为转录；不保存 Cookie 值。
- `httpx_original.report.json/.html`：原 HTTP 请求及完整解码 HTML。
- `httpx_regular_ua.report.json/.html`：普通 UA/语言请求对照及完整解码 HTML。
- `fresh_normal_chrome.report.json/.html`：新普通浏览器的完整 DOM、报告和 HTML 哈希。
- `normal_own_session_revisit.report.json/.html`：仅复用诊断 profile、延长等待的结果。
- `summary.json`：第一组并行探测结果；再访问结果独立保存，不覆盖原报告。
- `plan.json`：生效的网络配置、测试边界和时间。

对应诊断脚本：
`workspace/public-benchmarks/gaia/compare_sd_browser_20261018.py` 与
`workspace/public-benchmarks/gaia/recheck_sd_normal_session_20261018.py`。
两者拒绝覆盖已有报告。`.visible-text.txt` 是 HTML 派生的辅助文本，可能包括隐藏元素，
不能把其中隐藏的“验证成功”片段当作已取得目录；保留完整 DOM 供复核。

前一轮 headless 截图和原请求仍在
`20261018-sciencedirect-access-check-v1/`，未覆盖。
用户原标签页未刷新、未改筛选、未清 Cookie；诊断临时标签页已关闭。

## 后续设计方向（未实施）

优先评估让浏览器工具连接用户明确授权的已有会话，或在任务内保留自己的持久浏览器会话。
需要验证时交给用户在该浏览器完成，再继续正常浏览；不把验证 Cookie 复制到其他客户端，
不伪装浏览器特征或绕过验证。

这是通用的浏览器会话生命周期问题，不应给 ScienceDirect 写特判。
改造前还需确认用户浏览器连接权限、会话隔离和关闭/清理策略；本轮只诊断，不修改生产实现。
也未重跑 GAIA、计算标准差或调用收费模型/Exa API。
