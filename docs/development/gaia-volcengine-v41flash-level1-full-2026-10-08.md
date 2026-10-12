# GAIA validation Level 1 全量：Volcengine `deepseek-v4.1-flash`（2026-10-08）

## 范围与口径

- 使用本地已授权的 `gaia-benchmark/GAIA` 2023 validation 元数据，Level 1 **53/53** 题，包含 **11 道附件题**；不排除附件。
- 模型：火山方舟 Agent Plan 的 `deepseek-v4.1-flash`，通过专属 `/api/plan/v3` 地址与官方 `arkruntime` SDK 调用。结构化搜索后端为 Exa。
- 每题最多 12 轮、300 秒。网络域 `*`，仅自动批准评测器核对过的 HTTPS 只读 `web_search`、`web_fetch`、`browser_render`；不自动放行下载、浏览器交互或通用命令。题目、答案和实际预测只保留在本地 Git 忽略的现场。
- 这是本项目的**单次本地验证集运行**，不是 GAIA 官方排行榜成绩，也不是多个批次拼接的结果。评分使用项目现有 `gaia_answer_matches`；未按本轮题目调整评分或提示词。

## 输入、启动与预检现场

输入元数据：`D:\my-agent\workspace\public-benchmarks\gaia\dataset\2023\validation\metadata.parquet`，SHA-256 为 `d9141bad0081af438d1ee36d188c5197035dc22a01f64e3f2ee17e45469518e9`。验证集共有 165 题，其中 Level 1 为 53 题；11 个 Level 1 附件最初未落地，随后从已授权的 Hugging Face 仓库下载到元数据指向的位置，逐个确认存在，总计 1,086,908 字节。未下载或复制其他级别的附件。

第一次启动在**模型调用前**被评测器预检拒绝：`load_gaia_cases(require_attachments=True)` 先验证整个 165 题元数据中的所有附件，再筛 Level 1；报错的 task ID 属于未选的其他级别。修正 `scripts/run_gaia_eval.py` 为先读取安全路径、筛选本次题目，再仅验证被选题目的附件；补了“未选附件缺失不阻塞，已选附件缺失仍报错”的单元测试。首次启动没有留下结果目录，也没有混入正式批次。正式启动前确认 53 题、11 个附件均可用。

正式运行命令（密钥通过本机用户环境注入，未写入命令或报告）：

```powershell
$env:MY_AGENT_VOLCENGINE_API_KEY = [Environment]::GetEnvironmentVariable('MY_AGENT_VOLCENGINE_API_KEY', 'User')
$env:EXA_API_KEY = [Environment]::GetEnvironmentVariable('EXA_API_KEY', 'User')
uv run --extra public-eval python -m scripts.run_gaia_eval `
  --dataset-root workspace/public-benchmarks/gaia/dataset `
  --metadata workspace/public-benchmarks/gaia/dataset/2023/validation/metadata.parquet `
  --output-directory workspace/public-benchmarks/gaia/20261008-volcengine-v41flash-level1-full-v1 `
  --limit 53 --level 1 --provider volcengine --model deepseek-v4.1-flash `
  --max-turns 12 --max-seconds 300 --network-domain '*' `
  --web-search-backend exa --approve-web-reads
```

现场根目录：`D:\my-agent\workspace\public-benchmarks\gaia\20261008-volcengine-v41flash-level1-full-v1`。`manifest.json` 记录模型、参数、元数据哈希、53 个有序 task ID 和开始时间；`results.json` 是逐题终态，`predictions.jsonl` 是模型输出，`cases/<task_id>/events.db` 是各题完整事件现场。正式运行时工作区存在未提交改动，所以 manifest 的 `git_commit` 只是参考，**不能单独证明代码冻结**。

## 结果

终端汇总：`selected=53, correct=33, paused=15, harness_errors=0`。对 `results.json` 二次核算的互斥终态：

| 分组 | 题数 | 正确 | 正常结束但答错 | 审批暂停 | 运行失败 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Level 1 全量 | 53 | 33 | 2 | 15 | 3 |
| 无附件 | 42 | 32 | 2 | 5 | 3 |
| 带附件 | 11 | 1 | 0 | 10 | 0 |

按全部 Level 1 题目为分母，本轮本地正确率为 **33/53 = 62.26%**。无附件题为 **32/42 = 76.19%**；附件题为 **1/11 = 9.09%**。附件题只有 `.txt` 那题完成且答对；其余 10 题都因 `run_command` 待审批而暂停。多数二进制附件（`.docx`、`.xlsx`、`.png`、`.pptx`、`.mp3`）此前尝试 `inspect_file` 时出现 `UnicodeDecodeError`，随后转向通用命令。这是当前附件解析/授权链路的显著能力缺口，不能只归因于模型本身。

15 次暂停的待批工具分布：`run_command` 11、`web_download` 3、`browser_interact` 1。3 次运行失败分别是：`7673d772-ef80-4f0f-a602-1bf4485c9b43` 达到 `wall_time_seconds` 上限；`8e867cd7-cff9-4e6c-867a-ff5ddc2550be` 和 `935e2cff-ae78-4218-b3f5-115589b19dae` 在终局 `tool_choice=none` 时仍收到模型工具调用，被运行时拒绝。2 次正常结束但评分不正确的 task ID 是 `c365c1c7-a3db-4d5e-a9a1-66f56eae7865` 与 `e1fc63a2-da7a-432f-be78-7c4a95598703`；两者都具备 `FINAL ANSWER` 格式，不能算格式失败。

53 题合计记录输入 1,973,759 tokens、输出 188,135 tokens；逐题 `duration_ms` 合计约 43.50 分钟。这些是运行记录值，不是计费金额，也不等于服务器实际负载时长。

## 完整性与复核

`manifest.selected_task_ids`、`results.cases[].task_id` 顺序完全一致；结果 53 条、预测 53 行、独立 `events.db` 53 份。`scripts.audit_gaia_runs.audit` 可从事件库只读复算每题工具、审批和终态；没有 `harness_error`。关键文件 SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| `manifest.json` | `061226a05a159a0d8d8c71d9047f54cce71d6b29f917f38abf029fa35289ce89` |
| `results.json` | `2eb52d753ca3f6d11ecde37aa934b4ea163504543b32920a462d4073ff360b1e` |
| `predictions.jsonl` | `f7f079c2b1e345e1228c19e8848352dbfc9cd2d8184e2758e687bc037abc3ef3` |

复核命令：`uv run python -m scripts.audit_gaia_runs workspace/public-benchmarks/gaia/20261008-volcengine-v41flash-level1-full-v1`。它输出各题的事件元数据，不复制题目与答案；指定题目的完整事件可在对应 `events.db` 中核验。暂不把本轮分数与之前不同模型、无附件或部分题重跑的数字作直接因果比较。

评测器预检修正后的回归：`uv run --extra public-eval --extra dev python -m pytest -q` 为 **393 passed、9 skipped**；目标脚本 Ruff 检查通过，Pyright 为 0 errors、0 warnings。
