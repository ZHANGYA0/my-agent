# GAIA Level 1 未成功题选择性复验（2026-10-08）

## 口径

基线为 `workspace/public-benchmarks/gaia/20261008-volcengine-v41flash-level1-full-v1`：Level 1 共 53 题，33 题答对、15 题暂停、3 题失败、2 题完成但答错。附件能力补齐后，DOCX `cffe0e32-...`、XLSX `7bd855d8-...`、MP3 `99c9cc74-...` 已在独立单题复验中答对。本轮从基线未答对的 20 题中排除这 3 题，仅复验剩余 **17 题**；原已答对的 33 题也未重跑。53 题的覆盖无重叠、无遗漏。

本轮使用同一已授权 GAIA 2023 validation Level 1 元数据、火山 Agent Plan `deepseek-v4.1-flash`、每题最多 12 轮/300 秒、Exa 搜索、公开网络域名白名单 `*`、仅 HTTPS 网页只读动作逐次评测审批，并额外只批准本题音频附件转写。不自动批准本地命令、HTTP 网页或下载文件。当前机器 Docker daemon 未运行，未启用容器内命令审批。没有修改题目、标准答案、评分器或 Agent 代码。

新现场：`workspace/public-benchmarks/gaia/20261008-final-retry-17-v1`。`manifest.json` 记录精确 17 个 task ID 和运行参数，`results.json` 为逐题结果，`predictions.jsonl` 为模型回答，`cases/<task_id>/events.db` 为原始事件。三个主文件 SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| `manifest.json` | `530e7887b8570f1000b8bf5435a6799d815c4aa18f04dc66ff5ec553d2d1a656` |
| `results.json` | `e6d22e6eb3956c27762a4ee5389d5da3f05cd84e510af6e835e33f17ee094a08` |
| `predictions.jsonl` | `a487be7a55f63f6cf8d1233523eeb0bda29513aa66f4bfe321e2c8ecab6e3a81` |

## 结果

本轮 **17 题中 6 题答对、1 题完成但答错、8 题暂停、2 题失败；评测器错误 0**。

| Task ID | 基线 | 本轮 | 主要现场 |
| --- | --- | --- | --- |
| `1f975693-876d-457b-a649-393859e79bf3` | 暂停 | 暂停 | 音频转写成功后要求 `ffprobe` 读取时长，待命令审批 |
| `23dd907f-1261-4488-b21c-e9185af91d5e` | 暂停 | **答对** | 搜索、网页读取与结果再检索闭环 |
| `4b6bb5f7-f634-410e-815d-e673ab7f8632` | 暂停 | 暂停 | 要下载公开 PDF，`web_download` 待审批 |
| `5cfb274c-0207-4aa7-9575-6ac0bd95d9b2` | 暂停 | 暂停 | XLSX 解析成功后要求探测 `openpyxl`，待命令审批 |
| `65afbc8a-89ca-4ad5-8d62-355bb401f61d` | 暂停 | 暂停 | XLSX 解析成功后要求检查 ZIP 内部，待命令审批 |
| `72e110e7-464c-453c-a309-90a95aed6538` | 暂停 | **答对** | 搜索与网页读取闭环 |
| `7673d772-ef80-4f0f-a602-1bf4485c9b43` | 失败 | 失败 | 持续检索，300 秒 `wall_time_seconds` 耗尽；运行时按预算正常停止 |
| `7d4a7d1d-cac6-44a8-96e8-ea9584a70825` | 暂停 | 暂停 | 要读取 `http://archive.org/...`，非 HTTPS，不在自动审批范围 |
| `8e867cd7-cff9-4e6c-867a-ff5ddc2550be` | 失败 | **答对** | 网页搜索与结果再检索后完成；部分网页访问失败但自行恢复 |
| `9318445f-fe6a-4e1b-acbf-c68228c9906a` | 暂停 | 暂停 | 图片读取成功；后续要读取 `http://en.wikiversity.org/...`，待审批 |
| `935e2cff-ae78-4218-b3f5-115589b19dae` | 失败 | 失败 | 第 12 轮模型在 `tool_choice=none` 时仍返回工具调用，运行时拒绝；存在模型/适配层可靠性问题 |
| `a3fbeb63-0e8c-4a11-bff6-0e3b484c3e9c` | 暂停 | **答对** | PPTX 仅用 1 次 `inspect_file` 读取 8 页文字后完成，无命令审批 |
| `c365c1c7-a3db-4d5e-a9a1-66f56eae7865` | 答错 | 答错 | 搜索后正常给出答案，格式合规但与标准答案不符 |
| `cca530fc-4052-43b2-b130-b30968d8aa44` | 暂停 | 暂停 | 棋盘图片读取成功；要求探测 `python-chess`，待命令审批 |
| `e142056d-56ab-4352-b091-b56054bd1359` | 暂停 | 暂停 | 要执行穷举计算脚本，待命令审批 |
| `e1fc63a2-da7a-432f-be78-7c4a95598703` | 答错 | **答对** | 网页搜索、读取与 `calculate` 后完成 |
| `f918266a-b3e0-4914-865d-4faa564f1aef` | 暂停 | **答对** | 对附件的 `inspect_file` 不支持后改用 `read_text_file`，再计算得到答案 |

本轮 6 道新增答对与此前已证实答对的 36 道互不重叠，故 **53 题中已有 42 题在某次运行中答对**，覆盖率为 `42/53 = 79.25%`。相对最初单次完整运行的 `33/53 = 62.26%`，增加了 9 个“已有答对证据”的题目（先前单题复验 3 题 + 本轮 6 题）。**79.25% 是跨批次的累计可答对覆盖率，不是一次 53 题全量运行的正确率，也不是 GAIA 官方排行榜成绩。**

## 剩余问题与复核

8 个暂停中，5 个是通用命令审批、2 个是 HTTP 非 HTTPS 网页读取、1 个是文件下载审批。暂停不等于答错。两个失败分别为预算耗尽和模型违反 `tool_choice=none`；后者值得单独诊断。另有 1 题完成但答案错误，属于回答质量问题。`inspect_file`、`view_image` 和音频转写在相关题目的事件中均有成功调用，没有重现旧的二进制解码故障。

复核命令：`uv run --no-sync python -m scripts.audit_gaia_runs workspace/public-benchmarks/gaia/20261008-final-retry-17-v1`。逐题可查看相应 `events.db` 的 `tool.proposed`、`tool.completed`、`tool.approval_required` 和终态事件。本轮没有提交或推送代码。
