# GAIA Level 1 剩余 11 题：逐题现场、设计修复与复验

日期：2026-10-09。对象为上一轮选择性复验中未解决的 11 题；原始现场在 `workspace/public-benchmarks/gaia/20261008-final-retry-17-v1/cases/<task_id>/events.db`。逐题事件以 `tool.proposed`、`tool.completed`、`tool.failed`、`tool.approval_required` 和 `run.*` 为准，题目与标准答案取本机已授权的 GAIA 2023 validation Level 1 元数据。本次**没有修改题目、标准答案或评分器**，也没有自动批准本地命令。

## 先说结论和口径

本轮修的是可复用的能力边界，而不是题目特例：XLSX 颜色与坐标的分页读取；图片的局部读取和原图尺寸传递；直接读取网页 PDF；在直连被本机 DNS 拦截时，使用 Exa 的已知 URL 内容提取；坏 JSON 工具参数在执行前拒绝并回传可修正错误。Exa 内容接口的请求形状遵循项目内 `build-with-exa` 指引：已知 URL 用 `/contents`，默认 `highlights`，需要精确原文时用 `text`，检查逐 URL `statuses`，且不把 `text` 和 `highlights` 同时发送。

`20261008-remaining9-design-retry-v1` 是在两道 XLSX 单题答对后，对其余 9 题使用原 12 轮/300 秒、火山 `deepseek-v4.1-flash`、Exa 搜索和原审批边界的统一复验：**3 答对、4 暂停、1 超时、1 答错**。其后又做了 BBC、图片、无搜索和加长预算的诊断性单题复验。不能把不同批次的最佳结果合并称作一次 53 题的正确率；搜索 GAIA 原题或评测日志的结果也不能视为干净的能力证据。

## 逐题现场

| Task ID 前缀 | 原失败现场 | 这次的复验和判定 |
| --- | --- | --- |
| `1f975693` 音频页码 | `transcribe_audio` 已给出全部页码，模型仍请求 `ffprobe` 查时长而暂停；并非转写失败。 | 同一 12/300 配置复跑直接用转写答对，未请求命令。**模型工具选择波动**，不能归功于代码修复；未添加无必要的音频专用补丁。 |
| `4b6bb5f7` BBC 剧本 | 官方 PDF 的 `web_fetch` 被本机 DNS 的非公网解析拦截；随后 `web_download` 待审批。 | 直接 PDF 解析和 `exa_contents` 已提供通用只读路径。首次 9 题复验仍因模型改试 HTTP 而暂停；强化错误指引后的单题复验：直连被拒 → `exa_contents(mode=text)` 读取官方 BBC 剧本文字 → 答对 `THE CASTLE`。这是**可见的能力修复**，没有放宽私网拦截。 |
| `5cfb274c` 绿色地块 | 旧 `inspect_file` 只返回单元格文字，地图关键颜色丢失；模型试图探测 `openpyxl` 命令。 | `include_styles=true` 后取得全部绿色单元格；联网复验答对，但随后搜索了 GAIA 题目原文，**结果有污染风险**。无搜索复验读取颜色后想运行图算法，因命令审批暂停。独立只读检查显示绿色子图有度为 1 的单元格，标准答案 `No` 有明确依据；Agent 的无搜索独立求解仍未验收。 |
| `65afbc8a` 彩色路线 | 旧 `inspect_file` 未暴露蓝色障碍与落点颜色，模型要读 XLSX 内部 ZIP 而暂停。 | 带颜色和坐标的 `inspect_file` 后，不用外部命令/搜索即可给出第 11 次落点 `E3` 的 `F478A7`。联网配置及**无搜索**复验均答对。 |
| `7673d772` Cornell 法规 | 20 次工具调用、300 秒耗尽，主要为多跳页面定位；工具本身有返回。 | 同配置复跑 180 秒答对 `inference`，轨迹仍只用原网页和结果检索工具。说明此前是路径/耗时波动，**不是新增 Exa 内容工具修复**；不为此加题目特例。 |
| `7d4a7d1d` Girls Who Code | 找历史年份时模型请求 HTTP archive.org URL，超出评测的仅 HTTPS 自动审批范围。 | 同配置复跑 70 秒通过 HTTPS 搜索路径答对 `22`，未修改审批规则。属于搜索路径波动。 |
| `9318445f` 密集分数截图 | 原图能读，但模型转向 HTTP Wikiversity 而暂停。后来发现图片像素进入模型时，工具结果的宽高被丢掉，模型又请求 Python 查尺寸。 | 现在 `view_image` 可传受限 `region`，模型能看到原图尺寸并反复裁切。联网单题复验答对，但搜索了 GAIA 原题，**有污染风险**。无搜索首次遇到模型坏 JSON 导致整题失败，协议修复后能正常完成，但漏数一个重复的 `30/5`，仍答错；精确视觉抄录**未解决**。 |
| `935e2cff` Wikipedia 日志 | 直连 Wikipedia 被 DNS 非公网解析拦截；原 12 轮还出现模型在 `tool_choice=none` 返回工具调用，运行时安全拒绝。 | 新 Exa 内容工具已读到 Wikipedia 日志 API，但 12/300 复验仍超时。20 轮/600 秒诊断在 502 秒答对 `research`；期间模型搜索 GAIA 原题/公开评测日志，且预算不同，**不能作为干净的同口径提升**。原 `tool_choice=none` 异常本次未复现，也未声称已修复。 |
| `c365c1c7` 总统出生地 | 模型只看单个搜索摘要，给 `Honolulu, Quincy`，与标准答案 `Braintree, Honolulu` 不符。 | 再次搜索后仍给 `Honolulu, Quincy`。现场有资料把 John Adams 出生地列为历史地名 Braintree，也有资料按今天地理位置写 Quincy；模型把“出生地名称”和现代坐标/行政地名混算。属**证据定义和来源冲突处理**，未写一条 Braintree 特例。 |
| `cca530fc` 国际象棋图 | `view_image` 成功，随后请求 `python-chess` 命令验证走法，R2 暂停。 | 再次暂停于本地计算命令；`view_image` 本身可用。容器沙箱没有可用 Docker daemon，不自动批准宿主机任意代码。**环境/审批未解决**，不能把暂停当成答错。 |
| `e142056d` 30 枚硬币 | 模型要运行穷举脚本做最坏情形优化，R2 暂停。 | 同配置仍要求运行脚本而暂停。基础 `calculate` 不承担通用组合优化；无可用容器时保持审批边界，**未解决**。 |

## 通用设计变更与验证

1. `inspect_file` 的 XLSX 路径可选择 `include_styles=true`：按工作表/行分页返回 `A1=值 [fill=#RRGGBB]`，包括有填充色但无文字的单元格；原纯值模式不变。测试覆盖空白彩色格、坐标、分页、非 XLSX 拒绝。
2. `view_image` 可选择有边界校验的像素矩形 `region`。原图哈希和尺寸先核对，裁切只在 Provider 边界的内存中生成，不落盘；图片输入正文明确写原图尺寸和裁切坐标。测试覆盖尺寸、越界、裁切像素大小和篡改后的拒绝。无搜索图片复验显示已使用裁切，但密集图逐项计数仍可能失误。
3. `web_fetch` 对完整、非加密且最多 100 页的 PDF 做受限文本提取；最多 500 万字节响应、50 万字符正文，不写工作区文件。原 HTML 行为不变；本地模拟 PDF 测试通过。BBC 域名在此机器被解析为 `127.0.0.1`，私网校验仍拒绝直连。
4. Exa 已知 URL 内容工具 `exa_contents`：仅在配置 Exa 时注册，`highlights`/`text` 二选一，检查 `statuses`，结果记录 `cached`/`crawled` 来源，按 `offset_chars` 分页。不接收本地/私网字面 IP 或未授权域名；只有评测中**精确 HTTPS 只读调用**纳入既有网页审批自动通过。BBC 官方 PDF 的真实单题复验验证了完整链路。这里的来源事实是 Exa 提取，不能误写成目标站点实时直连成功。
5. Provider 遇到格式不完整的工具参数时，不猜测或执行：保存受限的原始片段为内部标记，Runtime 在权限判断与执行之前产生 `tool.failed`，告知模型重新生成 JSON。测试验证工具没有被执行、模型可在下一轮纠正。图片无搜索首跑的坏 JSON 失败因此有通用兜底，但后一轮的最终答错是另一个问题。

## 安全边界和剩余事项

- 本机 `downloads.bbc.co.uk` 与 `en.wikipedia.org` 解析到 `127.0.0.1`；直连校验拒绝是正确行为，不应关闭。Exa 是独立的远程内容服务，仅提供公开 URL 的可选提取，且保留审批和来源记录。
- Docker Desktop 已尝试启动，但 `docker info` 仍无法连接 Linux daemon。评测只自动审批网络隔离容器内的普通命令，**没有**自动批准宿主机 `run_command`。因此棋局和穷举题的停顿是明确的验证边界。
- 两道附件题在联网复验时出现 GAIA 原题搜索；Wikipedia 长预算复验还搜索了公开评测日志。它们能揭示工具行为，却不应计入“干净正确率”。公开测试集很难仅凭一次联网答对证明泛化。
- 总统出生地题涉及历史地名与现今坐标/行政区的定义冲突；图片题涉及重复文本的精确视觉计数；Wikipedia 题在 300 秒预算下仍超时。这些都没有用标准答案硬编码。

## 可核验现场与命令

每个目录均有 `manifest.json`（参数与 task ID）、`results.json`、`predictions.jsonl`、`cases/<task_id>/events.db`（完整事件），可按 task ID 追溯。主要目录及 `results.json` SHA-256：

| 目录 | SHA-256 |
| --- | --- |
| `20261008-xlsx-style-retry-v1` | `BB17C21DCA0E20712A80D5F8504D3AAA5A937BD5C2535851A8CA3DB0D7A0C743` |
| `20261008-remaining9-design-retry-v1` | `E045FF39FC4AAA65768258D80DBC62850AA1E1B4F8227D15041629257CE32371` |
| `20261008-bbc-exa-fallback-v1` | `115DA69BC4163A38A1C83D23045BABDBE4F6ACDA39B56195F3736FB2A9460B13` |
| `20261008-image-dimensions-retry-v1` | `137237B20419EA55ACA1CEFA22D282D8D898176C97509E6A7F3630BAC3E4B39A` |
| `20261009-xlsx-no-search-validation-v1` | `7F38985AB847D526655688478247306C4DE6D211D83820991EBF6281CEF2C01A` |
| `20261009-image-no-search-validation-v1` | `734D0152CFD7C372FB4406CAA0D066A480CB0081B67491712A815C9925FB8F1E` |
| `20261009-image-no-search-protocol-retry-v1` | `5930CAF019A26A36E3BCCF1A92EB4EAF4BDACE66465CC756AB86AD7C88E3AA2C` |
| `20261009-wikipedia-long-budget-v1` | `0583FB78660394A41D8A4C3E20C8EFCD641E5B9F6C1A05722B68645B73958DCF` |

测试：`uv run --no-sync python -m pytest -q` 得到 **407 passed、9 skipped**；改动文件的 Ruff 检查通过，Pyright 为 **0 errors、0 warnings**。所有新工具与协议分支均有单元回归测试。
