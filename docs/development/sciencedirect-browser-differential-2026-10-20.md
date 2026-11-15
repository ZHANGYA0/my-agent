# 日常 Chrome 与 Agent 专用窗口：差异诊断

## 本轮目标与边界

先找原因，不改生产实现，不把 webdriver 差异直接等同于根因。
保留用户已经成功的日常 Chrome 页面，不刷新、不读取 Cookie 内容。
只修改诊断脚本和测试；不修改浏览器信号、站点代码、安全策略或既有配置目录。

## 1. 已经确认的事实

日常 Chrome 已由用户人工验证，并实际读到 333 本书、第 1/4 页；
Navigation Timing 显示 HTTP 200、HTTP/2。通过扩展连接/读取本身并不必然导致失败。

本轮在同一天重新打开 Agent 窗口，沿用原专用配置目录与原启动参数。
首次主文档响应实际为 403、`cf-mitigated: challenge`，不是缓存或 Service Worker 返回。
**首次出现验证对两种浏览器都可能正常，不能只用这一项判断人工验证是否成功。**

## 2. 逐项对照

| 项目 | 日常 Chrome | 专用 Chrome | 目前能得出的结论 |
| --- | --- | --- | --- |
| Chrome/Chromium UA 与 UA-CH | 155，Windows | 相同 | 没发现版本/UA 不一致 |
| 语言、平台、时区 | zh-CN/zh，Win32，Asia/Shanghai | 相同 | 没发现这些基础环境差异 |
| 并发数、内存提示、触摸点 | 22、16、0 | 相同 | 没发现这些设备提示差异 |
| Cookie 功能开关 | true | true | 仅证明开关开启，不证明验证 Cookie 已持久化/被接受 |
| 安全上下文、crypto.subtle、WASM/WebGL/IDB 接口 | 存在/可用 | 相同 | 仅接口层检查，不冒充完整渲染、加密或存储测试 |
| webdriver | false | true | 差异已确认，尚未证明因果 |
| DPR / 屏幕逻辑尺寸 | 1.5 / 1280×800 | 1 / 1920×1080 | 存在缩放/屏幕呈现差异，未改变它们来试过验证 |
| 采样时页面状态 | visible，focused | hidden，未聚焦 | 不等于点击时也隐藏；需人工前台验证结果才能判断 |
| crossOriginIsolated | false | true | 挑战响应有 COEP/COOP，不能把响应产生的隔离状态直接当浏览器缺陷 |
| 主文档 HTTP 协议 | h2 | h2 | 排除“主文档完全不支持 HTTP/2”这类说法，不证明子请求路线相同 |
| 页面展示出口 IP | 101.227.12.253 | 同一值（本轮文本/前轮截图） | 不能据此认定所有子域名、验证请求的路由也相同 |

专用窗口首次环境采样时 outerWidth/outerHeight 为 160×28；
再次只读核对已是 1200×850，CDP 窗口状态 normal，但文档仍 hidden/未聚焦。
这可能反映最小化/遮挡/前后台切换，不能称为一直没有窗口，更不能直接认定验证失败原因。

日常环境原文：`workspace/verification/sciencedirect-chrome-20261020/daily-detailed-environment.json`。
专用环境原文：新现场的 `before-click-environment.json`，后续最终状态写入 `after-click-environment.json`。

## 3. 启动参数与工具路径审计

读取实际根进程，而非仅凭源码推测：本轮两个 Chrome 根进程中，
PID 42116 的命令行对应原专用配置目录，带以下参数；另一根进程 PID 32168 没有额外启动旗标。
后者没有通过扩展读取进程 ID 直接绑定，故只作为日常默认启动的对应候选，不把 PID 映射写成已证实事实。

专用参数：`--no-first-run`、`--no-default-browser-check`、
`--disable-background-networking`、`--disable-component-update`、`--disable-sync`、
`--autoplay-policy=no-user-gesture-required`、`--remote-debugging-address=127.0.0.1`、
`--remote-debugging-port=0`、独立 `--user-data-dir`、
`--host-resolver-rules=EXCLUDE *`、`--start-minimized`。

实际专用进程不是 headless，没有 `--disable-gpu`，也没有改 UA 的参数。
不能把旧的临时无头 worker 启动参数误认为本轮共享窗口的实际参数。

工具 worker 在连接后会临时设置 1280×720、DPR 1 视口并启用 Fetch 拦截；结束时有清理。
但 **10 月 19 日捕获到人工点击后重复 403 的现场是直接 CDP 导航，不经过该 worker**，
因此临时视口或 Fetch 拦截不是那次失败所必需的因素；这不是在证明这些设计对其他情形完全无影响。

## 4. 降低采集干扰的同日复核（已完成，仍失败）

之前完整抓取启用了 Runtime 控制台观察、被动点击脚本、跨域目标自动附加和响应正文读取。
这些是诊断行为，不应默认认为它们绝对无影响。

本轮增加 `--network-only` 模式，保持原启动参数、配置目录和 webdriver 不变：

- 只启用顶层 Network/Page 元数据记录。
- 不启用 Runtime.enable，不注入脚本或点击监听，不自动附加 iframe，不读取响应正文。
- 为保存原文状态做只读 Runtime.evaluate 与截图，不伪装任何浏览器属性。
- 本轮不精确记录人工 pointerdown，不能把空点击事件列表解读为用户没点。
- 这是一组“减少诊断干扰”的对照，不是已经隔离出某一个单独 CDP 方法的因果实验。

实际启动：北京时间 2026-10-20 11:19；
新 page_id `50508ccf-971e-49f6-ac8c-559f7879728e`。
现场：`workspace/verification/browser-session-20261018/sciencedirect/manual-click-20261020T031923Z/`。

主站首响应：HTTP 403、h2、服务端地址 203.22.241.11、Ray `a4d4e1ad2bc5a591-LAX`；
验证 iframe 主文档：HTTP 200、h3、服务端地址 104.18.94.41。
这证明请求到达服务端，不是本地白名单拒绝；不证明验证已获通过。
用户反馈：**“验证框再次出现”**。随后写入该现场 `stop.json`，于北京时间
11:46:34 正常停止采集，完成 `report.json` 和 `after-click-environment.json`。

本轮结果与现场：

- 共观察 168 个响应，目录主文档共 14 个响应，全部为 HTTP 403。
- 最后一个目录响应时间为北京时间 11:44:48.909901，HTTP/2，
  `cf-mitigated: challenge`，Ray `a4d506b8c821a609-LAX`，不是磁盘缓存或 Service Worker 返回。
- 最终正文仍是 `Are you a robot?`，没有真实目录；导航性能记录也显示 403、reload。
- 本轮没有点击监听，也没有 iframe 内部请求的完整覆盖。**不能给出准确点击时间，
  不能把 14 次目录响应都算成人工验证尝试，也不能声称已取得这次验证完整的 POST 链路。**
- 最终采样时页面 hidden、未聚焦；这不是点击瞬间的状态，不能据此认定用户未切到前台。
- 报告中 `captcha_actions=0`、`llm_calls=0` 是脚本操作次数；空 pointer 列表不代表用户没有点击。

结论：在不启用控制台观察、不注入点击监听、不自动附加子目标、不读取响应正文的情况下，
仍复现人工验证后重复挑战。因此这些附加诊断行为**不是本次失败的必要条件**。
本轮仍有 CDP 连接、Network/Page 观察、只读求值与截图，不能把它称为完全没有调试的对照。
也不能由此推导 webdriver 就是原因。

### 对本轮加载错误的进一步核对

`Network.loadingFailed` 共 70 条，均为
`ERR_BLOCKED_BY_RESPONSE.NotSameOriginAfterDefaultedToSameOriginByCoep`，分为 5 类、每类 14 次：

- `assets.adobedtm.com` 的三个脚本资源（包括 AppMeasurement/ActivityMap）。
- `sciencedirectassets.com` 子域上的站点 favicon 和 Elsevier SVG 图片。

目录挑战响应本身带 `Cross-Origin-Embedder-Policy: require-corp` 和
`Cross-Origin-Opener-Policy: same-origin`。这些错误说明挑战页加载部分跨域资源时受该响应策略约束，
**不能把它们改写成验证码核心请求断网，也不能认定禁用浏览器跨域保护就能修复验证**。
本轮未覆盖 iframe 内部全部网络事件，故也不能反向宣称验证码子请求没有错误。

### 设置策略检查的边界

尝试通过已连接的日常 Chrome 打开 `chrome://settings/cookies` 做只读检查，
连接明确拒绝：仅允许 http/https 协议。此路径已停止，没有改用原始 CDP、读取个人配置文件
或其他浏览器入口绕过。因此 Cookie/第三方存储的具体设置仍未完成对照。

本轮没有清空任何浏览器数据、复制凭据、修改生产参数或代点验证码。

## 5. 还不能确定的内容

- 网站究竟依据哪条规则再次挑战：客户端没有服务端规则日志。
- 独立配置/验证凭据、启动参数、缩放及前后台状态各自的作用尚未被单因素隔离。
- 日常浏览器早期网络事件已被缓冲区淘汰；读取结果 `truncated=true`、0 条匹配事件，
  **不能解释成日常浏览器没有失败请求或没有网络活动**。
- 本轮没有回放用户账号会话、复制验证 Cookie、强开日常 Chrome 调试端口或使用隐蔽模式。

### 后续最有区分度的人工对照（启动受阻，验证未执行）

不再让用户在相同条件下反复点击。下一项应保留专用配置目录，用普通 Chrome 启动方式
打开它，不启动 Agent 调试连接，再由用户人工验证；先仅关闭该专用实例，不能关闭日常 Chrome
或删除配置目录。此项需要人工配合，当前没有擅自关闭或重启窗口。

- 若能通过：缩小到 Agent 启动/调试方式这一组条件；仍不足以单独证明 webdriver 因果。
- 若仍失败：再考虑普通启动下全新测试配置目录的对照，用来区分既有配置/会话状态。
- 每项只改变明确的一组条件，并记录成功目录或挑战页及时间；不伪造浏览器属性、迁移 Cookie
  或降低安全保护。若仍只能观察到服务端重新挑战，具体规则需要网站方结合 Ray ID 核查，
  不把客户端猜测写成确定根因。

用户回复“继续”后进行的前置检查与实际结果：

- 重新读取 Chrome 根进程：仅有日常 Chrome 候选 PID 32168；没有命令行包含原专用配置目录的进程。
  之前专用实例已经退出，因此本轮没有终止任何 Chrome 进程或关闭用户窗口。
- 原专用配置目录仍存在；没有删除、清空或复制其中的数据。
- 按 computer-use 技能读取完整操作、安全与确认说明，并用其窗口枚举 API 保存启动前的窗口清单。
- 尝试以既有 Chrome 可执行文件、原 `--user-data-dir`、`--new-window` 和目录 URL 启动；
  不请求远程调试，也不带 Agent 原有其他启动参数。这原本是一组“普通启动”对照，
  不是只改变 webdriver 的单因素实验。
- **执行工具在 CreateProcess 阶段拒绝请求：`rejected: blocked by policy`。命令没有执行，
  没有新窗口、没有新网络现场，也没有可供用户点击的新验证码。**
- 收到拒绝后停止该启动路径，没有换 shell、Python、浏览器接口、快捷方式或其他方式重试绕过。
- 本项只能记为“启动受阻，验证未执行”，不能算成功、失败，或用于推导根因。

后续需要人工按原专用配置目录完成普通启动，才能继续这一项对照；在此之前保持根因未确定，
不改 my-agent 生产启动参数。日常 Chrome 保持原状。

本次启动前检查及拒绝结果：
`workspace/verification/sciencedirect-chrome-20261020/ordinary-launch-attempt-20261020T071607Z.json`。

### 用户要求继续后的能力检查与旧现场复核

本轮实际做了以下检查，没有继续空等用户点击：

1. 只读枚举现有 Chrome 窗口，没有发现已重新打开的 ScienceDirect 专用窗口；
   没有关闭、切换或读取无关业务标签页内容。
2. 完整读取 computer-use 技能及其操作、安全、确认说明。
   支持的 `launch_app` 仅接收应用标识，没有可传入原配置目录的启动参数字段。
   不能借运行窗口、终端 UI、脚本或快捷方式包装来绕过前述启动拒绝。
3. 按 plugin-management 技能搜索 Chrome/browser 能力；本次返回的云浏览器等插件
   不能完成本机原配置目录的等条件对照，没有安装或推荐不相干插件，也没有改连接权限。
   此搜索结果不是在宣称整个插件目录绝不存在其他能力。
4. 对 10 月 19 日既有抓取做离线复核，找到两次人工点击后共同出现的控件警告，
   时间线如下（北京时间）：

| 事件 | 第一次 | 第二次 |
| --- | --- | --- |
| 人工 pointerdown | 15:33:06.410 | 15:33:24.431 / 24.900 |
| 验证 iframe 响应 HTTP 200 | 15:33:07.267 | 15:33:25.829 |
| `Cannot find Widget` 警告 | 15:33:07.598 | 15:33:25.946 |
| 主站验证请求响应 HTTP 200 | 15:33:07.870 | 15:33:27.003 |
| 目录再次 HTTP 403 / challenge | 15:33:10.052 | 15:33:31.812 |

警告原文分别为：

```text
[Cloudflare Turnstile] Cannot find Widget cf-chl-widget-8qw3o, consider using turnstile.remove() to clean up a widget.
[Cloudflare Turnstile] Cannot find Widget cf-chl-widget-j5dv1, consider using turnstile.remove() to clean up a widget.
```

这说明存在控件状态/生命周期相关线索，但**不是证明网站控件存在导致失败的缺陷**：
警告也可能发生在成功提交流程的页面清理期间，缺少日常成功窗口的同类控制台记录来对照。
没有调用警告中建议的 remove/reset，也没有修改网站脚本。
HTTP 200 只代表这些响应的传输状态，不代表验证成功或已取得有效放行凭据。

官网的[控件生命周期说明](https://developers.cloudflare.com/turnstile/get-started/client-side-rendering/)
解释 reset/remove 操作；[客户端错误码说明](https://developers.cloudflare.com/turnstile/troubleshooting/client-side-errors/error-codes/)
给出超时、加载及通用失败的错误码。没有找到可把本现场这一警告唯一映射成失败原因的官方依据，
不能据此直接修改 Agent。旧现场的三个未捕获异常均为 Adobe AppMeasurement 脚本加载失败，
不能将其写成验证码脚本本身崩溃。

精简后的可核对时间线：
`workspace/verification/sciencedirect-chrome-20261020/retrospective-widget-timeline.json`。

同时补齐诊断文件对 `ci` 验证路径中不透明参数的脱敏；只替换验证路径后缀，不丢弃事件、
状态、时间或警告内容。两个现场分别仍保留 735、1337 条事件。
诊断回归测试 7 项通过（19.56 秒），Ruff/Pyright 通过；
XML：`workspace/verification/sciencedirect-chrome-20261020/diagnostic-mode-tests-followup.xml`。
没有重跑 GAIA、调用 LLM、创建新的验证码尝试或修改 my-agent 生产代码。

当前实际阻塞仍是：普通启动的等条件对照无法由本轮获准的工具执行。
不能承诺稍等就能准备好窗口，不能要求用户直接打开 profile 文件夹（它不是浏览器启动入口）。
需要人工完成该启动步骤或获得产品提供的合规启动能力后，才有新的对照结果可分析。
在此之前保留根因未确定，不把 webdriver 或上述控件警告当成确定原因。

### 用户主动提出手动启动：交接准备

用户明确表示“我可以帮你启动对照的窗口”后，仅做只读前置检查：
既有 Chrome 可执行文件和原专用 profile 目录均存在，匹配该专用配置目录的 Chrome 进程为 0。
没有再次通过执行工具发起被拒绝的启动，也没有操作日常 Chrome。

交接用户手动以原 profile、`--new-window`、原目录 URL 启动普通 Chrome，
不加远程调试、Agent 附加旗标、属性伪装或安全保护禁用参数；不清空或复制数据。
本项同时改变启动参数与调试连接这一组条件，不冒充 webdriver 单因素实验。
用户先反馈新窗口是否打开、是否直接进入目录；若出现验证，再由用户手动点击一次并反馈结果。
在收到反馈前，本项仍为“等待人工执行”，不是已验证通过或已复现失败。

用户随后明确要求“你重试下”，按原执行工具和原启动命令仅重试一次，没有换脚本、入口或参数。
结果仍在 CreateProcess 阶段返回 `rejected: blocked by policy`，命令未执行，窗口未打开。
重试后停止启动请求；此结果属于调试工具执行受限，不是 ScienceDirect 的响应，
也不能用来推导 my-agent 浏览器验证失败的原因。

### 普通启动的原专用配置目录：人工验证已通过

用户手动执行普通启动命令后反馈：“出现人机验证页面，我手动点击了一次，直接进入了”。
随后只读进程核对发现 Chrome 根进程 PID 12384，其命令行实际为：

```text
chrome.exe --user-data-dir=D:\my-agent\workspace\verification\browser-session-20261018\sciencedirect\.my-agent\browser-sessions\ba030aad-bee3-4bb4-8218-1fc76471159b\profile --new-window https://www.sciencedirect.com/browse/journals-and-books?contentType=RW
```

这确认使用原专用 profile，没有远程调试旗标或 Agent 的其他附加启动参数。
窗口枚举发现唯一目录页标题：`Browse journals and books - Page 1 | ScienceDirect.com - Google Chrome`。
尝试用 computer-use 只读核验时，窗口最初被最小化；按文档恢复后，
该工具因无法足够可靠地确定浏览器 URL 而明确停止了本轮 Computer Use。
已停止，没有换通道绕过。没有取得本次成功页正文、截图或 HTTP 状态，
不能把用户反馈和窗口标题写成独立捕获的 HTTP 200。

用户随后在该新窗口的扩展列表中检查并反馈“没有”（针对 ChatGPT 扩展）。
此项按用户反馈记录，不扩大解释为整个配置目录绝无任何其他扩展或内置组件。
没有安装、禁用或修改扩展，没有读取、复制或清空 Cookie。

目前结论：

- 原专用 profile 在普通启动条件下可以人工验证通过；其存在本身不是必然失败条件。
- ChatGPT 扩展不是本次通过验证的必要条件；它影响控制连接能力，不能与网站放行混为一谈。
- 普通启动同时移除了多项启动参数与调试连接，不是 webdriver 的单因素对照。
- 这些是顺序进行的试验，时间、服务端判定和成功后的会话状态可能变化。
  不能据此彻底排除所有存储/网络因素，也不能在后续自动进入目录时就认定原问题已修复。
- 后续应拆分启动参数组与调试连接做对照；当前成功窗口先保留，不自动刷新或重启，
  不急于安装扩展增加变量。尚未修改生产代码，根因仍未唯一确定。

## 6. 本轮改动与验证

仅修改 `scripts/capture_sciencedirect_manual_click.py`，增加低干扰模式和环境证据；
新增诊断模式单元测试：验证只发送 Network.enable/Page.enable，且配置失败必须抛错，不能谎报 ready。
这些测试不调用浏览器、LLM 或外部网站。最终静态检查及测试结果见后续执行记录。

实际执行结果：诊断模式 2 项单元测试通过（10.52 秒）；本轮诊断脚本和测试的 Ruff、Pyright 均通过。
XML：`workspace/verification/sciencedirect-chrome-20261020/diagnostic-mode-tests.xml`。

没有改 my-agent 生产参数或逻辑，也没有把官方“自动化环境不受支持”的说明当成本案例的唯一根因证明。

官方资料：

- [Cloudflare 浏览器、模拟及开发者工具兼容性](https://developers.cloudflare.com/cloudflare-challenges/reference/supported-browsers/)
- [循环验证以及非致命的 PAT/DNS 探测错误](https://developers.cloudflare.com/cloudflare-challenges/troubleshooting/challenge-solve-issues/)
