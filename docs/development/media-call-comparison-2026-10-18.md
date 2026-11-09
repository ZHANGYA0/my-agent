# 120 秒视频取帧：人工成功与 Agent 失败的调用对照

## 结论

**本次自主运行的直接缺口是调用组合和失败后的证据处理，不是精确取帧工具已经不可用。**
上次人工成功用了“带时间入口＋先等待＋精确 seek＋截图”；Agent 从未执行这一完整组合。
它先从普通入口 seek，失败后换成带时间入口，却只截图，不再 seek，因而没有验证目标时间。

但不能把普通入口 seek 说成非法用法：其参数是合法的，只是在当前站点／访问环境中无法取得目标段。
工具在这条路径上的访问／初始化可靠性仍有限；错误反馈也没有自动提供已验证的恢复路径。
因此应区分“工具具备能力”“特定入口能否供给媒体”和“Agent 能否正确组合调用”，不能用一个‘超时’概括全部问题。

## 两次历史调用究竟有什么不同

### 上次人工成功：k-final-visibility

```json
{
  "url": "https://www.youtube.com/watch?v=nvaLkvUkW0w&t=120s",
  "timeout_seconds": 100,
  "steps": [
    {"action": "wait", "wait_ms": 5000},
    {"action": "seek", "selector": "video", "time_seconds": 120, "wait_ms": 500},
    {"action": "screenshot", "destination": "frame.png"}
  ]
}
```

返回 `requested_seconds=120`、`actual_seconds=120`、`ready_state=4`，
帧区间 `[120,120.033333)`，`screenshot_verified=true`；人工看图确为游戏画面。
原诊断带只读观测插桩，下文另用**无插桩的正式工具**复现，排除只能在诊断脚本中成功的解释。

### 上次 Agent 自主运行

1. 事件 67：seek 少了 selector，参数校验失败；Agent 自行修正。不是后续两次超时的原因。
2. 事件 81：普通 `watch?v=...` 入口，直接 `seek(video,120)`，再截图；总超时 120 秒。
   内部 seek 超时，无已验证截图。
3. 事件 97：仍是普通入口，仅给 seek 增加 `wait_ms=3000`，仍超时。
   **此 wait_ms 是 seek 成功后的延时，不是跳转前等待，也不扩大内部 seek 等待时长。**
4. 事件 333：换成 `watch?v=...&t=120s`，等待 10000 毫秒后普通截图；**没有 seek 步骤**。
   工具返回 `media_observations=[]`，不能证明截图属于 120.000 秒。
5. 事件 349、602：Agent 看了该普通截图及其放大图，但之后对赛道给出错误的确定性结论。

## 新增受控对照：不是再跑整题

2026-10-18，使用正式 `BrowserInteractTool → SandboxedChromiumInteraction → LocalProcessSandbox`，
与生产装配的浏览器路径一致。没有 LLM 调用，没有诊断源码插桩，不使用登录态、Cookie 或播放凭据。
每次新建匿名浏览器配置，网络安全策略不变。按 A、B、C、C、B、A 顺序执行，共 6 次。

| 组别 | 入口与步骤 | 结果 |
| --- | --- | --- |
| A：复刻 Agent 正式 seek | 普通入口 → seek 120 → 截图，整体上限 120 秒 | 0/2；均为 `MEDIA_SEEK_TIMEOUT` |
| B：补前置等待 | 普通入口 → 等 5 秒 → seek 120（成功后等 0.5 秒）→ 截图，整体上限 100 秒 | 0/2；均为 `MEDIA_SEEK_TIMEOUT` |
| C：原成功组合 | 带 `t=120s` 入口 → 等 5 秒 → seek 120（成功后等 0.5 秒）→ 截图，整体上限 100 秒 | 2/2；均验证到 `[120,120.033333)` |

**B 与 C 只改了入口的 `&t=120s` 参数。** 因此在本组对照中，关键差别不是等待 5 秒、
整体超时更宽、换工具或换模型，而是页面初始化时是否带目标时间。
成功的两张图片均已另外人工打开，确为相同目标游戏场景，不是封面或错误页。
2/2 是小样本复现，不承诺网站入口永久稳定。

四次失败都约 20～23 秒结束，未耗尽 100／120 秒整体上限，错误状态均为
`actual_seconds=121, ready_state=1, network_state=2, media_error=0`。
121 秒是工具内部用于建立帧观测的探测位置，不是将题目要求改为 121 秒；超时发生在这个阶段。

## 为什么时间入口有帮助

原成功现场在工具 seek 之前就观测到：实际位置 120 秒、readyState=4，缓存区间 `[118.6,140.001]`。
这意味着目标附近媒体已由网页初始化取得，工具再做严格定位，不必从开头跨段请求目标媒体。
原失败协议诊断则显示目标区间没缓存，后续服务端响应只有控制／保护信息而没有媒体块。

新对照只保留正式工具返回值和图片，没有再次抓协议；因此可以确认**调用入口差异的可复现效果**，
但不能声称新对照也逐个测到了相同的服务端保护数字状态。

## 问题应归到哪里，怎么处理

- **精确定位与截图校验能力：可用。** 无插桩正式工具已连续两次成功，且图片经过实际查看。
- **普通入口跨段加载：仍失败。** 是合法调用遇到站点／访问路径限制，不能解释为 Agent 传错 120 秒。
- **自主恢复策略：存在缺口。** Agent 没把能加载目标片段的入口和精确 seek 组合起来；
  更严重的是最后把未经验证的普通截图当作确定的目标时间证据。
- **工具易用性：仍有改善空间。** 不应要求模型凭空知道某个站点的恢复技巧；
  可评估明确区分普通截图／精确媒体帧的返回提示，以及有界初始化与恢复设计。
  不能把本题视频地址或标准答案写进规则，也不能把 URL 时间参数本身当成验证。

本轮仅完成归因与复现，**没有修改生产代码、给 Agent 注入提示、重跑整题或增加正确题数**。
这一对照不证明 Agent 收到准确图片后必然能识别正确赛道；后者仍须独立端到端验证。

## 现场入口

- [六次调用的参数、结果、耗时及代码指纹](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-call-comparison/results.json)
- [第一次无插桩成功图片](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-call-comparison/03-C-prior-success/frame.png)
- [第二次无插桩成功图片](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-call-comparison/04-C-prior-success/frame.png)
- [原人工成功现场](D:/my-agent/workspace/public-benchmarks/gaia/20261018-media-root-cause/k-final-visibility/result.json)
- [原 Agent 逐步调用现场](D:/my-agent/workspace/public-benchmarks/gaia/20261018-mario-autonomous-after-fix-scenes-v1/7a4a336d-dcfa-45a0-b014-824c7619e8de.md)

浏览器适配器源码指纹在原成功、原自主运行以及本轮六次调用前后均为
`2c39db67eeff1c878fb1602abe1dae2f9c8f1c5ab72afaaf5c20a272721460bc`。
本轮不依赖整个共享工作区指纹一致；确认的相同范围是此适配器、所调用的正式工具链与可见参数。
