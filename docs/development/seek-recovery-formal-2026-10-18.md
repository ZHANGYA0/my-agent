# 精确取帧恢复与统一日志：正式实现记录

## 本轮目标

不新增工具或 action，增强现有 `browser_interact` 的 seek，记录失败与恢复，
先验证正式工具，再用新会话完成 Mario Kart 原题。
任务：`7a4a336d-dcfa-45a0-b014-824c7619e8de`。

**最终摘要：** 正式实现完成；Agent 一次完整运行中自行恢复、取得并查看准确 120 秒帧，
识别正确赛道并查到原始纪录。最终输出 `1:41.61`，因既有两位／三位小数冲突，原始严格评分仍为 0/1。
全程 8 分 11.90 秒，失败与恢复均有现场；未重复整题刷分。

## 已实现

- 初次精确定位失败后，按实际媒体状态做一次有界正常播放恢复。
- 仍失败时，只对已知支持目标时间初始化的播放器、纯 wait/seek/screenshot 序列，
  做一次全新匿名播放器重建；共享本次调用剩余预算，不无限重试。
- 不改写未知站点或签名参数地址，不复制登录状态，不重放填表、提交、点击或下载。
- 帧区间、截图前后状态和可见性校验保持严格；未添加本题视频 ID、赛道或答案规则。
- 普通截图明确返回 `page_screenshot_unverified`；精确媒体截图返回 `media_frame_verified`。
- 工具契约版本升为 2，输入参数不变；输出增加明确的截图验证类型。

## 统一日志

复用 `tool.progress` 事件，结构化事实位于 `progress.diagnostics`，与现有 run、call_id、工具契约版本关联。
记录尝试序号、策略、阶段、结果、错误码、数值播放器状态、缓存区间、耗时、剩余预算、工具代码指纹和交付路径。
正常阶段和中途失败均保留；最后成功不会把前面失败覆盖成一次“无异常成功”。
这些过程事件不加入模型会话；模型只接收最终工具交付。解析的播放器状态使用白名单，
不把网页正文、签名 URL、请求头或任意错误文本混入可信诊断字段。

## 工具验证过程

根目录：[正式工具验证现场](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-formal/)。

| 批次 | 结果／现象 | 原因与处理 |
| --- | --- | --- |
| tool-tests-v1 | 36 项 setup error，未实际执行 | 临时目录父路径尚未创建；XML 留存。修正测试准备后用新目录重跑，不修改断言 |
| tool-tests-v2 | 36 passed，103.81 秒 | 浏览器取消竞态、原有精确帧、截图保护、交互和诊断回归 |
| log-tests-v1 | 17 passed、1 failed | 日志集成测试使用只读 fixture 却继承 secret scope，被策略正确拒绝，工具未执行；修正 fixture scope，生产策略不变 |
| log-tests-v2 | 18 passed | 失败后恢复、预算、适配边界和 SQLite 统一日志持久化 |
| activation-tests-v1 | 4 passed，40.28 秒 | 需要正常 play 才加载的场景自动恢复；永久不可读、短预算失败关闭；普通截图明确未验证 |
| runtime-tests-v1 | 43 passed，10.93 秒 | 包含新增日志净化用例及既有 Runtime／工具失败边界回归 |
| final-check-v1 | 37 passed，7 deselected，73.96 秒 | 最终补充进程内阶段计时和截图失败阶段记录后，定向复核日志、诊断、截图保护与加载恢复；未把 deselected 计为通过 |
| audit-label-tests-v1 | 20 passed，9.36 秒 | 原题结束后修订审计用语：有文件但整体未交付时，保留路径且不冒称图片已验证；不改变取帧、恢复、模型输入或原始事件 |

以上批次存在重叠，不相加声称不同用例数或单次完整套件。最终定向 Ruff 通过，
相关生产文件和两份新增测试 Pyright 为 0 errors／0 warnings；不声称全项目静态检查通过。

正式工具直连实测早期两次均成功，34.379／35.926 秒；随后补充过程计时与截图失败阶段记录，
最终版本另做一次独立直连验证：39.457 秒成功，帧区间 `[120,120.033333)`，
`capture_verification=media_frame_verified`，实际图片已打开确认。
最终工具验证源码前后指纹见 `final-real-tool/real-tool-results.json`；早期记录未冒充最终日志版本。

最终版本现场：

- [正式工具最终实测结果](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-formal/final-real-tool/real-tool-results.json)
- [失败与恢复的完整过程记录](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-formal/final-real-tool/real-tool-1/progress.json)
- [SQLite 统一日志集成验证现场](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-formal/log-tests-v2/test_recovered_failure_is_dura0/events.db)
- [最终定向测试结果](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-formal/final-check-v1.xml)

## 原题完整复跑约束

- DeepSeek provider，`deepseek-v4.1-flash`，现有 Exa 搜索。
- 新会话、新隔离工作区，只使用原题及正式通用指令。
- 不复制实验图片，不提供已知赛道、答案、时间入口或恢复技巧；不中途纠正。
- 200 轮／18000 秒异常上限，关闭强制收尾，等待自然结束或实际终止。
- 使用既有评测审批白名单；不为了通过本题放宽网络访问控制。
- 如自主调用辅助视觉工具，另行报告；不得冒称全由主模型原生视觉完成。
- 分别核验：准确 120 秒帧、实际看图、赛道识别、历史日期和 150cc 类别、最终回答及原始严格评分。

原题现场根目录：`D:/my-agent/workspace/public-benchmarks/gaia/20261018-mario-seek-recovery-formal-v1/`。

## 原题最终结果：自主取帧与事实核验成立，严格评分仍未通过

只完整跑了一次，**8 分 11.90 秒、26 次主模型调用、44 次实际工具执行**，自然结束，
没有达到轮次／时间上限，没有强制收尾，没有中途提示或纠正。

- Agent 主动取得准确 120 秒帧并查看、放大：成立。
- 原始视频中赛道识别为 GCN Yoshi Circuit：成立，另查看起跑介绍画面并主动核验文字。
- 查询指定日期、150cc 历史纪录，读到原始值 `1:41.614`：成立。
- 最终答复：`FINAL ANSWER: 1:41.61`。
- 原始严格评分：**未通过，0/1**。原题要求秒数四舍五入到百分位，示例与标准答案却保留三位小数；
  本轮没有改评分器、容差、答案或追加本题专用输出要求，不将事实核验成功等同于原始评分通过。

`format_ok=true` 仅表示评测器格式校验成立，不代替上述精度争议复核。
主模型始终为 DeepSeek provider 的 flash；另有一次 Agent 主动调用的独立视觉服务
`doubao-seed-2.1-pro`（约 29.47 秒）核对画面文字，以及一次本地 OCR，不冒称全由主模型原生视觉完成。

## 可以逐步核验的执行链

| 事件序号 | 行为与结果 |
| --- | --- |
| 221 | 第一次 seek 缺少 selector，参数校验失败；Agent 自行修正 |
| 235 | 普通视频地址，不含时间参数；seek 120，接截图；90 秒整体预算 |
| 238～241 | 初次定位超时：实际 121 秒、readyState=1，缓存只有 `[0,9.833333]`；正常播放恢复失败；这些失败已存统一日志 |
| 242～243 | 工具自行选择一次匿名播放器重建，共享尚余约 61.7 秒预算 |
| 244～247 | 目标段就绪；精确定位到 120，帧区间 `[120,120.033333)`；截图前后验证成功；总计约 37.31 秒 |
| 252 | 同一工具调用完成，交付 `gg_120.png`，类型 `media_frame_verified` |
| 262～287 | Agent 查看准确图片，随后局部放大；图片像素实际随 view_image 输入，不是只得到路径 |
| 303～458 | 为确认赛道，额外核对 100、110、130、140、70 秒；其中存在下节所列失败，不删现场 |
| 382、397～402、468～481 | 主动列工作区并查看已落盘图片、放大赛道介绍文字 |
| 510～617 | 搜索 GCN Yoshi Circuit，读取 2023-06-07 的纪录快照与赛道历史表，并搜索目标行 |
| 651～652 | 续读历史表：Army 在 2023-03-10 的纪录为 `1'41"614`；下一次改进在 2023-06-15，晚于题目指定日期 |
| 668～676 | 主动 OCR 和辅助视觉核对介绍画面，视觉服务读出 Yoshi Circuit；人工也打开原图确认 |
| 797、841 | 再核对历史表时间范围及纪录值的独立搜索 |
| 865、868 | 按题面两位小数输出 `1:41.61`，自然结束 |

## 本轮其他失败：现象、原因、处理

1. **缺 selector：** 参数不完整，不是网站故障。Agent 收到确定性校验提示后自行补正。
2. **四次浏览器调用截图后仍整体失败：** 100、110、130、70 秒的帧定位与截图阶段已经完成，
   但随后的整页 HTML 超过 Agent 设置的 2 MB／1 MB 上限，返回 `source_response_truncated`。
   这是网页快照交付失败，不是图片没有生成。Agent 没有盲目重复同一请求，而是列出工作区，查看这些已存在的图片。
   100、110、130、140 四次请求原本由同一模型轮次批量提出，不能说成“它在逐次收到错误后仍忽略提示重试”。
3. **140 秒位置不一致：** 重建后目标已缓存，但观测时钟为 141.189736，未满足精确帧要求，
   返回 `MEDIA_POSITION_MISMATCH`，未交付图片。这次没有放宽精度或追加无限重试；更深层控制竞争原因待独立诊断。
4. **另一公开视频的 web_fetch 失败：** 1 MB 来源捕获预算不足，已保留错误；不影响已取得的历史表证据。

### 日志用语修订

原题执行版本在辅助 HTML 失败时，attempt 失败事实中的 `artifact_status` 使用 `no_verified_frame`，
但同一调用前面的 capture 事件和实际 PNG 证明它已完成截图。这个措辞容易将“整体未交付”混同于“没有文件”。

原题结束后，仅对审计记录作修订：若工作区中目标文件存在，写 `file_present_not_delivered` 并保留路径；
否则写 `no_verified_delivery`。**文件存在不等于证明它被本次调用生成或时间已验证**，精度仍以同一调用的帧与 capture 事实核对。
补了对应回归，20 项通过；Ruff／定向 Pyright 通过。没有修改原始事件库、工具输入、模型反馈、取帧算法或恢复策略，
没有为日志用语变化再消耗 token 重跑整题。本轮端到端验证对应的是日志措辞修订之前的明确源码版本。

网页快照超限与已生成图片的分阶段交付仍可进一步改善；本轮没有擅自提高用户传入的 max_bytes，
也没有将整体失败伪装成完整网页读取成功。140 秒控制竞争、其他站点／登录态恢复与图像清晰度不在本轮已验证保证内。

## 统一日志与复现完整性

- 实际 Agent 事件库含 **65 条结构化媒体过程事实**，均通过现有 `tool.progress` 落库，按 call_id 关联。
  最终成功调用的中间失败仍可读，不是只存临时实验 JSON。
- 离线检查所有实际模型请求，未发现这些诊断字段进入工具会话内容；最后一次请求仍保留 7 项图片结果。
  每次 view_image 结果均能离线还原一个原生图片输入。
- 搜索源过滤隔离 8 条已识别评测来源命中；离线泄漏启发式检查未发现交付结果中的已知答案源标记，不宣称绝对无污染。
- 主模型累计输入 2,085,562 tokens、输出 13,916；输入包含历史重复传入，不是唯一内容体积，也不是费用。
- 模型调用累计约 144.70 秒；浏览器工具累计约 216.99 秒；搜索约 59.36 秒；辅助视觉约 29.47 秒。
  工具耗时可能重叠，不直接相加当总时间。主要时间用于多时间点视觉核对，不是等待视频从头播放。
- 浏览器适配器在完整运行中始终为 `0267e339ad318009af6bf98702abee54b5398be4f3d56e9c53b17d806c3fcaa9`，
  与最终独立工具验证一致。本轮运行时没有修改生产代码，日志措辞修订发生在完整运行之后。
- 整体代码指纹开始为 `116522ab821068582a73d7276454f236137e2b0f94b950d462bde6bb1f6f29d9`，
  结束离线审计时为 `faed2ed7130c48ab4c9def4c062c7df77a5fa7b087ec197c42d06e397efd917f`。
  共享工作区另有 `context/tool_delivery.py`、`tools/builtin/results.py`、`tools/result_paging.py` 在运行期间被修改，
  已保留，没有覆盖；因此不声称整个工程运行于不可变快照，也不只凭时间戳推断进程具体加载版本。

## 最终现场入口

- [原题、最终答复及完整工具现场](D:/my-agent/workspace/public-benchmarks/gaia/20261018-mario-seek-recovery-formal-scenes-v1/7a4a336d-dcfa-45a0-b014-824c7619e8de.md)
- [原始结果与评分](D:/my-agent/workspace/public-benchmarks/gaia/20261018-mario-seek-recovery-formal-v1/results.json)
- [离线审计：媒体过程、图片输入、失败及历史表片段](D:/my-agent/workspace/public-benchmarks/gaia/20261018-mario-seek-recovery-formal-v1/audit.json)
- [Agent 自主取得并查看的准确 120 秒图片](D:/my-agent/workspace/public-benchmarks/gaia/20261018-mario-seek-recovery-formal-v1/cases/7a4a336d-dcfa-45a0-b014-824c7619e8de/workspace/gg_120.png)
- [Agent 自主取得并核对赛道文字的介绍画面](D:/my-agent/workspace/public-benchmarks/gaia/20261018-mario-seek-recovery-formal-v1/cases/7a4a336d-dcfa-45a0-b014-824c7619e8de/workspace/gg_070.png)
- [日志措辞修订后回归](D:/my-agent/workspace/public-benchmarks/gaia/20261018-seek-formal/audit-label-tests-v1.xml)

所有现场本地保留。没有 commit/push，没有改变正确题数或抹去失败记录。
