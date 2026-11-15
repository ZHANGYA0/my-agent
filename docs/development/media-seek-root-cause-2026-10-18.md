# 视频跳转后无画面：根因排查与工具修复

日期：2026-10-18。对象：Mario Kart 视频 `nvaLkvUkW0w` 的 120.000 秒取帧。

## 结论

不是简单的“再多等一会儿”，也不能将所有失败归为同一个原因。

1. **目标画面没有数据的主要可复现原因：当前匿名浏览器会话遭遇 YouTube 流保护限制。**
   HTTP 200 并不代表服务器返回了可播放视频。失败会话的后续响应只有保护和重试信息，没有媒体数据；
   目标位置没有缓存，浏览器无法解码，最终表现为 seek 超时。归类为网站／访问环境限制，不是“代码没把时间设过去”。
2. **同时发现并修复两项独立工具缺陷：取消请求错误中止浏览器，以及只验证底层帧、忽略网页封面遮挡。**
   这不是网站保护的根因；修复后网页自身的跳转仍能重现流保护限制。
3. **带时间入口在部分会话可解码目标帧，但仍须核对截图实际内容。** `c2`、`i` 的截图经人工核验确为游戏画面；
   `h` 虽通过旧底层校验，实际被封面遮挡，不能计为成功截图。可见性检查现已补上，拒绝该类截图。

全程没有 LLM 调用，没有再次全量跑题，没有修改数据集或评分，也没有提交／推送代码。

## 一、现场是什么

普通视频入口先收到开头一小段内容，缓存止于约 12～23 秒；把播放位置设到 120／121 秒后，
画面没有继续加载。仅知道 `readyState=1` 或 HTTP 200，无法判断原因。

因此这次同时收集：

- 视频请求的响应状态、实际响应体大小及完成情况；不记录请求头或签名 URL。
- 浏览器原生 Media 日志：视频／音频解码器、缓冲和 seek 状态。
- 网页 video 元素的实际时间、缓存区间、已解码帧数，以及网页播放器自己的状态。
- UMP 响应的类型、大小和流保护数字字段；不保存媒体字节、Cookie、播放凭据，也不改写或重放请求。

使用全新匿名浏览器配置，保持原有 URL 校验和请求拦截策略。不换 IP／UA，不注入用户 Cookie，
不获取或伪造保护令牌，也不尝试绕过网站访问控制。

## 二、确定的主要原因：服务器只返回控制信息，不再返回目标媒体

### 证据 A：原工具路径

现场：[f-tool-protection-status/result.json](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/f-tool-protection-status/result.json)。

普通入口请求精确取帧时：

```text
目标：120 秒；探测位置：121 秒
实际位置：121 秒，seeking=true，readyState=1
缓存：[0, 12.633333]，没有覆盖目标时间
媒体原生错误：无
```

连续 7 个后续视频响应：

```text
HTTP：200
实际响应体：105 或 107 字节（不是网页截图或终端截断后的大小）
UMP 组成：
  47：PLAYBACK_START_POLICY
  58：STREAM_PROTECTION_STATUS，字段 1=3、字段 2=10
  35：NEXT_REQUEST_POLICY
没有 21：MEDIA 视频数据块
```

UMP 的类型／长度均在浏览器已经收到的响应上离线解读，没有构造新的下载请求。
字段映射参考研究实现的 [StreamProtectionStatus schema](https://github.com/LuanRT/googlevideo/blob/main/protos/video_streaming/stream_protection_status.proto)：
字段 1 是 status，字段 2 是 max_retries。

原始研究将 status=3 解释为不能在没有有效来源证明令牌的情况下继续取得媒体；
status=2 则可先接收少量启动数据。该解释来自研究者对网站客户端的分析，**不是 Google 官方故障诊断声明**。
参见 [原始研究：When to Use a PO Token](https://github.com/LuanRT/BgUtils#when-to-use-a-po-token)。

即使不依赖状态名称解释，连续响应只有控制块、没有 MEDIA，目标缓存也始终为空，
已经直接说明“HTTP 请求完成”不等于“目标视频下载并解码成功”。

### 证据 B：不用工具精确取帧算法，仍有同样问题

现场：[g-fixed-site-protection/result.json](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/g-fixed-site-protection/result.json)。

该对照没有任何工具 seek 步骤，不进行 121 秒探测、帧边界查找或精度判断。
只调用网页播放器已有的 `seekTo(120,true)` 和 `playVideo()`，最多观察 30 秒，最后暂停。
这是网页自身控制接口的诊断对照，不是鼠标拖动进度条的独立 UI 测试，也不是官方稳定接口接入。

跳转前已正常播放到 1.095 秒，readyState=4，已解码 37 帧，因此不是“播放器还没初始化就直接操作”。
跳转后实际位置为 120 秒，但 readyState=1、seeking=true，缓存仍只有 `[0, 23.366666]`。
同时收到 9 个 105／107 字节的控制响应，均为 status=3，没有 MEDIA。

这说明去掉工具的精确取帧算法、取消先暂停再探测的步骤，仍不能让服务器下发目标数据。
本对照保持相同的匿名浏览器与网络保护路径，因此结论限定为当前访问会话／环境，不能扩大为“YouTube 对所有人都故障”。

### 证据 C：同一浏览器能够解码、精确定位和截图

现场：[h-fixed-timestamp-protocol/result.json](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/h-fixed-timestamp-protocol/result.json)。

打开带 `t=120s` 的入口，再执行原有严格 seek 和截图：

```text
首批响应体：2,364,034 字节，包含 79 个 MEDIA 块
首批媒体字节合计：2,362,741
流保护状态：2
随后响应：153,979 字节，仍包含 MEDIA，状态为 2
最终缓存：[118.6, 142.599999]
请求时间／实际时间：120.000 秒
目标帧区间：[120.000, 120.033333)
screenshot_verified：true
```

**重要更正：以上是底层解码和旧时间校验结果，不是截图可用性的最终结论。**
人工打开 [h 的截图](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/h-fixed-timestamp-protocol/frame.png)，
发现其上方仍覆盖视频封面；不能把它当成目标游戏画面的截图。该结果作为工具可见性漏洞的反例保留，见下节修复。
另一次 [i 的截图](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/i-timestamp-visibility/frame.png)
和 `c2` 截图经人工核对实际显示目标游戏画面，且 `i` 的 DOM 观测中 9 个采样点均直接命中 video。

这解释了为什么“有时带时间链接能成功”：**该会话初始取得的媒体已经覆盖 120 秒附近，不必依赖后来被限制的远距离新片段。**
成功和失败会话的关键差别是媒体是否实际送达，而不只是等待了几秒。
它与冷启动受限供给的研究描述相符，但不据此承诺固定下载额度或每次一定成功。

原生媒体日志也显示已选择可用的 H.264 视频解码器；不存在“必须先安装 ffmpeg 命令才能让这个浏览器解码”的证据。

## 三、独立工具缺陷：网页取消请求，不应导致整个浏览器退出

### 现象与原因

现场：[d-site-protocol/result.json](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/d-site-protocol/result.json)。

网页会在换流或回退时取消部分请求。工具可能先收到 `Fetch.requestPaused`，
但在发送 `Fetch.continueRequest` 时，该请求已经被网页取消，Chromium 返回：

```text
protocol method：Fetch.continueRequest
protocol error code：-32602
message：Invalid InterceptionId.
```

旧实现把它作为全局 CDP 故障，使尚可工作的页面也被中止。这是工具容错缺陷，
不是流保护状态 3 本身，也不能用它解释所有历史 seek 超时。

### 修复范围

在 [chromium_interaction.py](D:/my-agent/src/my_agent/tools/adapters/chromium_interaction.py) 中提取请求拦截处理，
只对以下组合不再中止整个浏览器：

- 方法是 `Fetch.continueRequest` 或 `Fetch.failRequest`；
- 错误码为 `-32602`；
- 错误信息严格为 `Invalid InterceptionId`（允许末尾句号）。

其他参数错误、权限错误、连接错误仍然失败；域名允许／拒绝判断不变，不绕过任何网络访问限制。
视频 seek、15 秒等待、帧区间与截图前后校验均未放宽，也没有加入 YouTube 专用绕过逻辑。

修复前源码指纹：`a228e4d0831db213de9d6b69c3d8a5f463d95a92a789d7ef8d22b5a430fef20d`。

仅取消容错修复阶段的源码指纹：`517cc7ab6663d72790ac92f7cb6642c45fb0ea2a1cd3d098dc8fb874cdef81eb`。
补充下节可见性修复后的指纹：`2c39db67eeff1c878fb1602abe1dae2f9c8f1c5ab72afaaf5c20a272721460bc`。

### 验证

- 7 项 Node 实际处理函数测试：正常允许／拒绝、已失效标识、其他参数／权限错误均覆盖。
- 包含现有媒体诊断、严格帧像素验证、表单／截图／下载验证的相关测试共 **33 passed，178.87 秒**。
- 另加 2 项真实 Chromium 取消竞态对照：先实际取消一个被拦截的请求，再尝试继续它。
  关闭新增容错以模拟旧致命错误路径时，浏览器操作失败且无截图；启用修复时页面继续并成功截图。
  **2 passed，39.72 秒**。这是同一真实请求竞态的行为对照，不冒称运行了整个旧 Git 版本。
- 初步修复范围 Ruff 通过、Pyright 0 errors／0 warnings；最终校验范围见下节。
- 修复后的网页播放器对照仍出现 status=3，说明取消容错修复没有消除网站侧限制。

测试源码：

- [Node 单元回归](D:/my-agent/tests/unit/test_chromium_interception_race.py)
- [真实浏览器取消竞态回归](D:/my-agent/tests/integration/test_browser_interception_race.py)

测试图片等保留在诊断根目录的 `local-tests/` 和 `cancel-control-tests/`。

## 四、补充工具缺陷：解码时间正确，截图却被封面遮住

### 现象和原因

`h` 的底层视频确实解码到 120 秒，旧代码校验了播放时钟、帧 PTS、暂停状态、媒体元素绑定及截图前后一致性，
但没有检查 video 是否真正显示在截图里。网页可能仍用封面层盖住视频。
因此 `screenshot_verified=true` 在这个现场是过度声明，必须更正，不能因最终帧时间数字正确就忽略实际图片。

### 修复和范围

截图前后增加通用、保守的 DOM 可见性检查：元素有面积、自己和祖先未被隐藏，
在视频矩形内的 3×3 个采样点中至少 5 个直接命中 video；否则返回 `MEDIA_FRAME_OBSCURED`，
不交付“已验证截图”。提示 Agent 通过正常播放器控件显示画面后重新定位，而不是删除网页遮罩。

这不是 YouTube 专用选择器规则，也不是逐像素一致性证明。
它可能保守地拒绝某些复杂布局，不能保证发现所有 CSS 遮挡（例如不参与命中测试的图层）；
工具说明明确限定了验证含义，LLM 仍需主动看图核验。没有自动移除网页元素、绕过访问控制或放宽时间精度。

### 实测与回归

- [j 现场](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/j-fixed-visibility/result.json)
  明确返回 `MEDIA_FRAME_OBSCURED`，不再把被遮挡画面认证成成功截图。
- 最终修复后的 [k 现场](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/k-final-visibility/result.json)
  通过严格时间校验 `[120.000, 120.033333)`，截图前后两次均 9/9 可见性采样点命中 video；
  [实际截图](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/k-final-visibility/frame.png)
  经人工查看确为游戏画面，不是视频封面。这是一次成功现场，不是访问稳定性保证。
- 在既有真实视频 fixture 中增加 `/covered` 页面：用不透明海报层盖住视频，时间仍可正常定位，
  但截图必须被拒绝且不产生交付 PNG。普通未遮挡帧的实际红／蓝像素检查仍通过。
- 含新遮挡测试的相关回归首次为 **31 passed、5 failed，200.68 秒**。
  5 项失败全部发生在诊断脚本的源码插桩锚点校验；增加可见性语句改变了旧锚点相邻文本，并非放宽／删除测试来规避失败。
- 修正 `scripts/diagnose_media_seek.py` 的插桩锚点后，仅重跑受影响的诊断测试：**6 passed，17.83 秒**，
  XML 记录在 `diagnostic-recheck.xml`。加上已通过的 31 项（其中 1 项重叠），最终相关 **36 个不同用例均已通过**，
  不冒称最后重新跑了一次完整 36 项套件。
- 单独复测一个未遮挡实际帧用例也通过（1 passed，52.50 秒）；不是新增不同用例。
- 最终生产代码、诊断脚本、新增 Node／取消竞态测试的定向 Pyright 为 0 errors／0 warnings。
  对旧的整份 `test_exact_media_frame.py` 额外启用严格类型检查时，报告 72 项类型问题，主要为未标注参数等；
  该范围未记为类型检查通过，也未在本轮扩展清理。运行测试的通过与全项目静态检查通过不是一回事。

## 五、不能混为一谈的其他观测

`c-tool-timestamp` 一次测试已缓存 `[118.6, 140.001]`、readyState=4，但返回位置不匹配；
原生媒体日志在极短间隔内出现 121 和 120 两次 seek。
这与网页初始化自带的时间跳转和工具控制发生竞争相符，但该次未记录完整的逐步帧检查值，
不将其伪装成已独立确认并修复的第二个 seek 算法缺陷。
工具拒绝把不一致状态标为精确截图是正确的；后续 `c2`、`h` 则通过同一严格校验。

这类控制竞争、HTTP 403、HTTP 200 但只有保护信息，是不同失败形态。
本轮的确定分类是：目标数据供应受网站保护限制；工具另有已确认并处理的请求取消容错和可见性验证问题。

## 六、仍未知的边界与后续处理

尚未确定为什么该匿名浏览器没有在这些会话中取得有效的持续播放校验状态。
现有证据不能区分网络出口、自动化浏览器环境、页面校验初始化等更深层因素，不能直接写成 IP 封禁或地区限制。

但这一未知不影响当前分类：服务器已明确只下发保护／策略块，而不是正常媒体，
网站自身播放器控制也无法补回目标数据。单纯增加等待、轮次或安装解码软件不是已证实有效的修复。

不生成保护令牌、不绕过校验，不把偶发的冷启动可读误报为站点访问已稳定。
遇到这类网站限制，应保留现场并明确告知证据不可得；普通截图不能冒充精确时间验证。

## 七、诊断过程的完整性

诊断根目录：[20261018-media-root-cause](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/summary.json)。

共 13 个浏览器诊断现场；其中 `a-tool-ordinary` 的初版观测脚本试图解析截短后的 JSON，
导致诊断自身失败，已排除出网站／工具归因证据。修正为安全文本记录后，在独立目录 `a2` 重跑，未覆盖原现场。
其余 12 个现场逐一保留；`d` 是实际工具取消竞态失败，不是同一个观测脚本错误。

`d` 的嵌套协议错误最初包含不必要的请求头和签名 URL，后已机械脱敏，记录脱敏前指纹；
错误类型、响应摘要、播放状态和结论均未改变。后续观测脚本只保存错误白名单字段。
协议解读只保存类型／大小／数字状态，不保存媒体字节或播放令牌。

所有诊断均记录生产代码与观测脚本指纹。没有改写先前 GAIA 执行库，没有新增正确题数，
本轮修复不代表原题已经全链路通过。
