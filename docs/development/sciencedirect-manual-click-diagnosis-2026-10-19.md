# ScienceDirect：人工点击后仍循环验证

## 结论

已经确认：不是用户没有点到、工具没有传递点击，或页面完全没有响应。
人工点击后，验证端点返回 HTTP 200，页面随后重新请求原目录；目录再次返回
HTTP 403，带 `cf-mitigated: challenge`，因此重新出现验证框。

用户另报：自己新开的浏览器一点验证就通过。该成功现场尚未独立采集，
浏览器种类、配置目录、会话和出口网络是否与 Agent 完全相同尚未确认。
目前应定位为 **Agent 专用浏览器环境/会话中的循环验证**，不能笼统说网站对所有访问都拒绝。
尚未确定导致重复验证的单一参数或网站规则。

## 现场与执行过程

实测日期：2026-10-19，以下均为北京时间。
观察同一 page_id：`ac91011a-2324-4c1b-abd0-f9663b8fedf4`。
采集停止后仍保留浏览器窗口，没有自动点击或重试验证码。

| 时间 | 事件 | 结果/可核对标识 |
| --- | --- | --- |
| 15:32:46.438 | 首次目录请求 | 403，`cf-mitigated: challenge`，Ray `a4ce17410996c961-LAX` |
| 15:33:06.410 | 验证 iframe 中的人工鼠标事件 | `isTrusted=true` |
| 15:33:07.267 | 验证 iframe 的 POST 响应 | 200，requestId `18668.30` |
| 15:33:07.870 | 主站验证 POST 响应 | 200，requestId `7060.33` |
| 15:33:09.880 | 页面重新请求原目录 | GET，requestId `D1A3E9F1870A5E8A7418F2F3C7BF58DA` |
| 15:33:10.052 | 目录响应 | 403，`cf-mitigated: challenge`，Ray `a4ce17d4cd32c961-LAX` |
| 15:33:18.054 | 新一轮验证 iframe 文档 | 200 |
| 15:33:24.431 / 24.900 | 新 iframe 的两次人工鼠标事件 | 同一新 iframe，不能将每个 pointerdown 等同于独立完整验证 |
| 15:33:25.829 / 27.003 | iframe 与主站验证 POST 响应 | 均为 200 |
| 15:33:31.812 | 原目录再次响应 | 403，`cf-mitigated: challenge`，Ray `a4ce1858d805c961-LAX` |
| 15:33:39.710 | 再次出现的验证 iframe 文档 | 200；与用户截图重新出现验证框一致 |

用户截图显示 Reference number `a4ce1858d805c961`，与第二次目录被挑战的 Ray ID 主体一致。
页面显示 IP `101.227.12.253`，不同于前一天记录的 `162.128.207.80`；
不能用前一天失败记录推断今天成功浏览器与失败浏览器的出口相同或不同。

采集脚本只在开始时正常导航一次，后续循环只读状态和截图。
人工点击后的目录重新加载不是诊断脚本循环调用 Page.reload，也没有更换 page_id 或配置目录。

## 原因分析：确定与未确定分开

### 已确定

- 请求实际到达外部服务，并得到 Cloudflare 响应，不是项目本地域名白名单拒绝。
- 点击之后存在验证请求与目录重新加载，不是“按钮没响应”。
- HTTP 200 只说明对应验证端点返回成功 HTTP 状态，不足以证明最终获得访问许可。
- 原目录两次重新加载均再次进入验证，没有取得目标目录正文。
- Agent 浏览器只读检查得到 `navigator.webdriver=true`；UA 为 Windows Chrome 155，语言 zh-CN。
- 目录重新请求的 ExtraInfo 显示携带 Cookie；关联 Cookie 没有记录 blockedReasons，响应 blockedCookies 为空。
  因为 Cookie 值和对象已脱敏，不能据此证明 `cf_clearance` 的存在、内容有效或服务端接受。

### 不能当作根因的旁支错误

- 验证子域名 DNS 查询失败：Cloudflare 官方说明部分验证子域名探测失败是正常、非致命现象。
- `/pat/` 返回 401：官方说明可以是设备不支持 Private Access Token 后的正常回退，不能单独作为故障证据。
- `Cannot find Widget`：发生于验证提交流程中，可能与组件清理有关；不能证明控件最初没有加载。
- Adobe 脚本、Logo 等 COEP/CORP 错误：未证明其导致访问拒绝，不关闭浏览器安全机制来尝试绕过。

### 仍需验证的假设

专用配置/会话、启动参数与自动化环境、观察器本身的影响，以及浏览器之间实际网络路径不同，
都尚未在仅改变一个因素的对照中被独立确认。Cloudflare 官方明确不支持自动化浏览器用于通过
生产挑战，这使运行环境差异成为重点排查方向，但不能把 `webdriver=true` 直接写成已证实根因。

## 处理结果与下一步

本轮完成了点击前后抓取及两次重复流程的核对，**尚未修复 Agent 访问问题**。
没有改生产浏览器参数，没有伪装自动化信号，没有复制用户成功浏览器的 Cookie 或验证令牌。

后续应先确认用户成功窗口的浏览器种类和使用方式，进行经用户授权的只读环境对照；
若需要网站侧精确拒绝原因，应向网站提供对应 Ray ID 查询规则日志。
工程上不能把“用户点击完成”或“验证端点 200”当成恢复成功，必须以目标页面实际可访问为准。
现有会话机制能保持页面，但本身不保证网站放行。

## 核验资料

现场目录：`workspace/verification/browser-session-20261018/sciencedirect/manual-click-20261019T073235Z/`。

- `events.jsonl`：735 条事件，包含 3 次可信人工指针事件、请求/响应、ExtraInfo、控制台、页面状态。
- `before-click.json/png`、`after-click.json/png`：点击前后页面现场。
- `user-after-click.png`：用户提供的再次出现验证框的截图副本。
- `report.json`：最终采集报告，停止原因 `user_diagnostic_stop`，0 自动验证码动作，0 LLM 调用。

安全与完整性边界：不是无删减 HAR。Cookie/授权信息和验证载荷按声明不落盘；
复核发现首版脱敏遗漏 `cf-chl-out` / `cf-chl-out-s` 及部分 URL 中的验证参数，
已补齐诊断脚本并对本轮 JSON/JSONL 做机械脱敏。保留全部 735 条事件、requestId、状态、时间、
错误和 Cookie 阻止原因，掩去验证输出及不透明路径后缀；不保留含令牌的额外副本。
脱敏检查和事件数量、3 次指针事件、3 个 403 挑战文档的断言通过；诊断脚本 Ruff/Pyright 通过。

官方核对：

- [Challenge Page 响应标识](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/detect-response/)
- [循环验证、PAT 401 与子域名 DNS 探测](https://developers.cloudflare.com/cloudflare-challenges/troubleshooting/challenge-solve-issues/)
- [受支持与不受支持的浏览器环境](https://developers.cloudflare.com/cloudflare-challenges/reference/supported-browsers/)

## 后续：日常 Chrome 接入检查

用户明确授权查看仍打开的日常 Chrome，之后要求先接通浏览器连接再比较。

- 浏览器连接清单两次均只有 Edge、Codex 内置浏览器和 MCP Apps，没有 Chrome；
  这证明 Chrome 尚未向本次工具会话提供连接，不证明扩展一定没有安装。
- Windows 窗口清单识别到标题为 `Browse journals and books - Page 1 | ScienceDirect.com - Google Chrome`
  的日常窗口；尝试只读页面状态时，电脑操作工具因无法可靠确认网址而自动停止。
  遵守停止要求，没有绕过检查或通过其他系统接口截图/注入该日常窗口。
- 已检索插件目录；云端浏览器插件不能连接这个已经通过验证的本地 Chrome，未建议安装不相关插件。
- 已查阅并打开 OpenAI 官方浏览器扩展设置说明：应通过桌面应用“设置 → 计算机使用 → Google Chrome”
  完成官方扩展的安装/连接，在同一日常浏览器配置中启用；连接状态应显示 Manage/管理。
- 安装与浏览器权限确认由用户完成。本轮没有通过 Codex UI 自动化操作设置，没有直接修改 Chrome 配置、
  注册表或强开个人浏览器调试端口。仅请求本任务涉及的 ScienceDirect 网站访问，不要求所有网站权限。

状态：等待用户完成官方连接流程，之后重新检查工具清单并读取已授权的 ScienceDirect 标签。
当前没有取得日常 Chrome 的 `webdriver`、网络时序或会话状态，不能声称对照已完成或根因已确定。

官方接入说明：[Browser extension](https://learn.chatgpt.com/docs/chrome-extension)。

用户随后提供 Chrome 商店截图：显示“此商品无法购买或下载”，并提示“请登录以查看此商品”；
右上角为“登录”。这是扩展安装入口的可用性问题，还没有完成 Chrome 连接。
截图没有地址栏，尚不能核对扩展 ID、入口 URL 或判断是账号、发布状态等何种原因。
不能认定登录必然解决，也不能据此断言扩展下架或存在地区限制。
再次核对官方文档仍指向应用设置中的商店安装流程，未找到该具体商店报错的官方解释；
下一步先请用户提供商店页面完整 URL，避免误装同名第三方扩展，不要求提供账号凭据。

用户提供完整 URL 后继续核验：

- ID 为 `hehggadaopoacecdllhhajmbjkdcmajg`。
- 本机官方插件包 `chrome/26.1007.71326/scripts/extension-ids.json` 及 browser 同版本配置均将其列为
  Chrome 的 storeExtensionId，完整 storeUrl 是 `https://chromewebstore.google.com/detail/chatgpt/hehggadaopoacecdllhhajmbjkdcmajg`。
  因此与当前安装包的预期扩展 ID 一致，但不是对远端发布状态的证明。
- 在未登录 Google 的临时内置浏览器会话中，直接打开 ID 入口和上述完整官方配置地址，均跳到
  `/detail/hehggadaopoacecdllhhajmbjkdcmajg/error`，页面显示同样的“此商品无法购买或下载”“请登录以查看此商品”。
- 这排除了“仅因手动粘贴了 /error 后缀”的解释。尚未验证登录后的结果，仍不能断言登录一定有效、
  已下架或存在地域/账号限制；官方公开安装说明没有解释这个 ID 的具体发布可用性。
- 未登录、未下载 CRX、未侧载扩展、未改浏览器或应用权限。核验用两个临时内置浏览器标签已关闭；
  用户日常 Chrome 和 ScienceDirect 页面均未操作。

下一项最小人工对照：若用户愿意，在本人日常 Chrome 登录 Google 商店后重新打开上述完整入口一次；
若仍不可用，应保留错误并通过官方应用反馈，不再循环更换相同 URL，不用第三方同名扩展替代。

## 用户要求下载原始安装包

2026-10-19 北京时间 18:11，用户明确要求寻找其他下载方式，下载后由其自行安装。
OpenAI 公开文档仍仅说明商店安装流程，未找到 OpenAI 独立离线包。
根据 Google 官方扩展分发文档，对其公开更新服务进行一次普通匿名请求，
返回 302 到 `clients2.googleusercontent.com`，后者实际返回 200 原始 CRX 文件。
没有尝试第三方镜像、伪造凭据、复制 Cookie、解包重打包或绕过商店授权。

- 原始文件：`workspace/downloads/chatgpt-chrome-1.26.1005.11759.crx`。
- 名称 ChatGPT，版本 `1.26.1005.11759`，1118362 字节，最低 Chrome 116。
- 预期与包内 ID 均为 `hehggadaopoacecdllhhajmbjkdcmajg`。
- 按 Chromium CRX3 格式验证全部 3 项签名，开发者公钥散列与扩展 ID 相符，
  且存在 Chromium 源码中固定的 Google 商店公钥散列对应的有效签名。
- 修改归档末尾一个字节的反向检查被 InvalidSignature 拒绝。
- SHA-256：`ba48b5957c5df4781bdb0aa6c84b83d9d272a86cc3f7e0b099e0f76de08bce64`。
- 报告：`workspace/downloads/chatgpt-chrome-download-20261019T101132Z.json`；
  脚本：`scripts/download_chatgpt_chrome_extension.py`。

下载成功不等于 Chrome 已连接，也不能保证 Windows Chrome 允许本地 CRX 安装。
本轮仅提供未改动包，没有执行安装、开启开发者模式、修改策略/注册表、绕过警告或扩大权限。
若正常安装被拒绝，应保留具体错误，不关闭安全保护强行安装。

来源：

- [Google 官方扩展分发与 Windows 安装限制](https://developer.chrome.com/docs/extensions/how-to/distribute/install-extensions?hl=en)
- [Chromium CRX3 格式](https://chromium.googlesource.com/chromium/src/+/refs/heads/main/components/crx_file/crx3.proto)
- [Chromium CRX 签名验证实现与固定商店公钥散列](https://chromium.googlesource.com/chromium/src/+/refs/heads/main/components/crx_file/crx_verifier.cc)

## 2026-10-20：安装后已连接日常 Chrome

用户报告安装完成后，工具清单实际出现 Chrome（配置名称“您的 Chrome”），
扩展连接 ID `479600f4-31e7-44bf-a368-70cb732c3a50`。这确认本次对话的 Chrome 连接已建立，
不表示 my-agent 生产实现已经接入此扩展。

当时日常 Chrome 中没有 ScienceDirect 标签，故仅新建一个任务标签
`257794544` 正常打开原目录，不操作其他用户标签。首次导航命令 10 秒超时，
随后查询实际页面已加载为验证页；没有因超时重复新建标签或刷新。

只读公开环境对照：

| 属性 | 10 月 19 日 Agent 专用 Chrome | 10 月 20 日连接扩展的日常 Chrome |
| --- | --- | --- |
| navigator.webdriver | true | false |
| UA | Windows Chrome 155 | 相同 |
| language / languages | zh-CN / zh-CN, zh | 相同 |
| platform | Win32 | 相同 |
| 目标页 | 人工点击后循环验证 | 本轮新打开仍显示验证页，尚未验证人工点击结果 |

日常页面显示 IP `101.227.12.253`，与前一天 Agent 页相同；这是跨日页面展示值对照，
不证明验证各子请求或用户此前成功浏览器的全部网络路径一致。
读取 cookieEnabled=true 仅是浏览器功能开关，没有读取任何 Cookie 内容。
这组证据确认一项环境差异，但尚不能证明 webdriver=true 是拒绝原因，
也不能将前一天用户报告“普通窗口可通过”当成本轮新页面已经通过。

网络诊断限制：首次 Network.enable 报
`Raw CDP is unavailable while Browser Use is resolving a paused document response.`。
查阅浏览器故障处理说明并读取一次当前页面后，仅重试一次，仍得到相同错误，停止重试。
没有通过调试端口、系统注入或其他通道绕过该限制。网络抓取尚未启动，不能说已拿到本轮完整请求。
只读 DOM 和截图仍可用：后续 Reference 从 `a4d483ada9ff08f4` 变为 `a4d48650383c08f4`；
截图时没有可点击框，不能据此声称控件一直未显示，也不能归因于用户操作或自动刷新。

现场：`workspace/verification/sciencedirect-chrome-20261020/environment.json`。
任务页面已按人工接管用途保留，等用户手动点击/反馈后再读取实际目录是否可访问。
本轮没有操作验证码、导出凭据或修改 my-agent 生产代码。

### 用户点击后：已核对真实目录成功

用户反馈“已点击，进入目录”后，仅在原 Chrome 标签 `257794544` 做只读检查，没有刷新：

- 页面标题 `Browse journals and books - Page 1 | ScienceDirect.com`。
- 页面显示 `Showing 333 books`，`Reference works` 勾选，`Page 1 of 4`。
- 可见真实书目，包括 Brain Mapping 与 Brenner's Encyclopedia of Genetics (Second Edition)。
- 页面仍有 Sign in 链接，不能把该访问成功直接解释为登录了 ScienceDirect 账号。
- 通过公开 Navigation Timing 读取 `responseStatus=200`、`nextHopProtocol=h2`、`type=reload`、
  `transferSize=49552`，确认不是把验证页或仅有正常标题的空白页误判为成功。
- 日常 Chrome 的 webdriver 仍为 false，UA、语言、平台与验证前一致。
- 原有 CDP 只读 Runtime.evaluate 本次可正常返回；此前无法启动的网络抓取不能追溯补录。
  本次 200 来自浏览器已有导航性能记录，不伪称捕获了点击后的完整网络过程。
- 成功页作为用户可查看的结果保留，未自动操作验证码、导出 Cookie 或执行工具动作重放。

结果：**本次对话通过官方扩展连接日常 Chrome → 人工验证 → 原页读取真实目录已通过**。
这不是 my-agent 自启浏览器已修好，也不是 ScienceDirect 历史统计题已经通过。

原因边界：

1. 反证了“只要接上浏览器控制/调试连接就一定无法通过”的说法：本轮连接后由用户验证仍获得真实目录。
2. 日常 Chrome 与自启专用 Chrome 的 webdriver 值不同是已核对事实；
   但配置目录、既有会话、启动参数及跨日服务端状态也不同，不能用这一组对照宣布单一因果关系。
3. 可将后续排查范围收敛到 my-agent 自启浏览器的环境、会话与网站的兼容性，
   而非 LLM 读表或用户点击没有发生。精确的网站拒绝规则仍需服务端日志或合适的受控对照。
4. 不通过伪装 webdriver、关闭安全保护或转移验证 Cookie 来尝试通过。
   一个可单独评审的工程方向，是保留现有浏览器后端，并支持用户授权的真实浏览器接入与人工验证后原页续读；
   本轮只验证了 Codex 扩展连接这条路径，没有擅自将它写成 my-agent 已支持的功能。

新增证据：`workspace/verification/sciencedirect-chrome-20261020/after-human-verification.json`。

用户要求继续定位、不要将 webdriver 直接当作原因后，追加了启动参数/基础功能/视口/前后台/网络对照，
并启动不带控制台观察或注入脚本的同日人工复核。
详细过程和每个假设的证据边界见[差异诊断记录](sciencedirect-browser-differential-2026-10-20.md)。

同日低干扰复核已结束：用户反馈“验证框再次出现”，采集于北京时间 11:46:34 停止。
本轮 14 个目录响应全部 403/challenge；关闭控制台观察与注入监听后仍复现，
故这些附加采集动作不是本次失败的必要条件。准确点击时间和 iframe 完整请求链本轮未记录，
不据此断言 webdriver 根因。详见上述差异诊断记录第 4 节及其现场路径。
