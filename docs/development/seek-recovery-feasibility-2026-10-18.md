# seek 内部恢复：可行性验证

## 结论

**核心方案可行：不新增工具、不新增 action、不改变调用参数，工具可以在内部恢复并取得准确帧。**
但要修正一个设计细节：本次环境中，同一浏览器会话内重新导航仍然失败；
改为一次有界的全新匿名播放器重建后，两次 120 秒尝试均成功。

这只是隔离原型验证，不是正式实现，也不是整道 GAIA 题已通过。
本轮没有调用 LLM，没有人工向正在执行的流程补参数，没有修改生产文件、数据集或评分。

## 调用方提供什么

两次成功尝试的输入均为普通页面地址，不含 `t=120s`，没有前置 wait：

```json
{
  "url": "https://www.youtube.com/watch?v=nvaLkvUkW0w",
  "timeout_seconds": 110,
  "steps": [
    {"action": "seek", "selector": "video", "time_seconds": 120},
    {"action": "screenshot", "destination": "frame.png"}
  ]
}
```

工具名和参数 schema 与正式 `browser_interact` 完全一致，已有 schema 等价测试。
视频地址和时间是实验输入，未写入恢复规则。恢复适配器只识别播放器类型和能力。

## 两版原型与真实网站结果

| 版本／输入 | 问题现象 | 处理和结果 |
| --- | --- | --- |
| V1，Mario 120 秒，第一次 | 普通入口 seek 超时，正常播放也未就绪 | 同会话带目标时间重新导航后，12 秒内目标未缓存；失败，38.651 秒 |
| V1，另一个 Sonic 视频 30 秒 | 定位算法完成，但截图可见性检查失败 | `MEDIA_FRAME_OBSCURED`；拒绝交付 PNG，8.008 秒 |
| V1，Mario 120 秒，第二次 | 同第一次 | 同会话重新导航仍失败，39.892 秒 |
| V2，Mario 120 秒，第一次 | 初始 seek 超时，正常播放失败 | 内部重建匿名播放器后成功，34.224 秒 |
| V2，Mario 30 秒 | 定位完成，但截图可见性检查失败 | `MEDIA_FRAME_OBSCURED`；拒绝交付 PNG，8.772 秒 |
| V2，Mario 120 秒，第二次 | 初始 seek 超时，正常播放失败 | 内部重建匿名播放器后成功，34.810 秒 |

保留全部六次真实调用，不能只报成功的两次。跨视频尝试并未成功，因此不宣称已验证普遍跨视频成功。
30 秒失败没有额外的失败截图：正式截图保护拒绝写入交付 PNG，现存证据是错误码和工具事件，
不能仅凭该错误码进一步断言具体是哪个网页覆盖层。

## 120 秒成功的证据

两次 V2 调用都记录到同一条自动执行路径：

```text
首次精确定位 → MEDIA_SEEK_TIMEOUT
正常播放恢复 → play_failed
内部重建播放器 → 尚余约 83 秒原调用预算
等待目标片段实际缓存 → target_buffered
重新执行原有精确定位算法 → 成功
截图前后状态和可见性验证 → 成功
```

返回均为：

```text
requested_seconds = 120.000
actual_seconds = 120.000
ready_state = 4
frame interval = [120.000, 120.033333)
screenshot_verified = true
```

两张图片均已另外打开确认：真实游戏画面，不是封面／错误页。
清晰度并未作为本轮成功条件，不能因此承诺后续赛道识别必定正确。

## 原因判断与可确认边界

**V1 为何不够：** 实测同一会话的目标时间重新导航后仍未取得目标缓存；
V2 在相同生产帧算法上换成全新匿名播放器初始化后成功。
因此“重新加载”不能含糊地等同于同页刷新，重建播放器是此次有效的恢复条件。
本轮没有抓取媒体协议，不能把同会话失败进一步精确归因为某个缓存、令牌或保护状态字段。

**哪些是通用逻辑：** 监测媒体状态、正常播放恢复、限制次数与共享预算、精确帧区间校验、截图一致性校验、失败关闭。

**哪些依赖播放器能力：** 从目标时间初始化。原型只对已验证支持该入口的 YouTube watch 页面提供适配，
未知站点不猜参数；带未知／签名参数的地址不改写。没有一条可对任意网页盲加时间参数的通用规则。
没有使用用户 Cookie、登录态、保护令牌或绕过访问控制。

## 安全与复杂度边界

- 最多首次定位、一次正常播放恢复、一次新播放器重建；没有递归重试。
- 重建共享原调用剩余时间，不重新获得完整超时；不足 20 秒不启动重建。
- 仅允许单次 seek、可选 wait、可选 screenshot 的纯读取序列重建。
  序列含 fill、click、submit、download 等步骤时，不重新导航、不重放这些动作。
- 原有精度／可见性检查不放宽；被遮挡、没有帧回调、越界或截图时帧变化，仍失败。
- 这只是匿名只读场景的恢复，不能用于需要保留登录态、用户表单或复杂交互状态的任务。
- 没有实现自动消除遮挡，也没有对视频清晰度作保证；普通截图的未验证时间提示尚未正式改造。

## 本地验证

不是单次全量套件，分四批完成：

| 范围 | 结果 | 证明什么 |
| --- | --- | --- |
| V1 实际浏览器与本地视频 | 17 passed，86.78 秒 | 原有 15 项帧区间／像素／边界／遮挡检查，加 2 项播放启动恢复与永久不可读场景 |
| 适配能力边界 | 13 passed | 未知域名／伪装域名／签名参数不改写；输入时间动态传入；含副作用步骤不允许初始化重放 |
| V2 重建编排 | 7 passed | 只重建一次、剩余预算传递、再次失败不递归、不支持场景不重建、公开 schema 不变 |
| V2 新播放器分支的真实本地浏览器检查 | 4 passed，23.13 秒 | 实际目标像素正确；遮挡和截图前后帧变化仍拒绝 |

共 **41 次测试执行全部通过**，其中最后 4 项是在新分支上重跑已有测试，不称为 41 个不同用例。
可控播放器的“需先启动播放”是故障注入：只有调用正常 play 后才设置真实视频源，
之后由真实 Chromium 解码并核对红／蓝像素；不是伪造成功返回值。
本地视频为固定帧率，尚未验证变帧率、直播、DRM、登录态和其他播放器适配。

## 现场

- [V1 三次真实调用：包括失败](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-recovery-feasibility/real-results.json)
- [V2 三次真实调用：包括遮挡失败](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-recovery-feasibility/real-results-v2.json)
- [第一次自动恢复的准确 120 秒图片](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-recovery-feasibility/v2-real-01-120/frame.png)
- [第二次自动恢复的准确 120 秒图片](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-recovery-feasibility/v2-real-03-120/frame.png)
- [本地浏览器 17 项结果](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-recovery-feasibility/local-results-v1.xml)
- [适配能力 13 项结果](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-recovery-feasibility/capability-results.xml)
- [重建编排 7 项结果](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-recovery-feasibility/rebuild-results.xml)
- [V2 实际像素／截图保护 4 项结果](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-recovery-feasibility/fresh-results-v2.xml)

原型及运行脚本均位于现场根目录，可独立核验。生产浏览器适配器前后指纹均为
`2c39db67eeff1c878fb1602abe1dae2f9c8f1c5ab72afaaf5c20a272721460bc`。
隔离原型通过 Sandbox 注入候选实现，无正式代码、提示词、工具列表或模型配置变更，无 commit/push。

**下一步可进入正式实现，但不能直接把原型当已交付：**
应将已验证的有界恢复拆入现有 seek／浏览器后端，补正式错误和尝试记录，
保留旧接口，完成回归后再做原题自主端到端验证。本轮没有更新任何 GAIA 正确题数。
