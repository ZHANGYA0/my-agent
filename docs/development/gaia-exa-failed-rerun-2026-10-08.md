# GAIA 旧批次未答对题 Exa 重跑记录（2026-10-08）

## 目的与边界

响应“搜索后端换为 Exa 后，重跑刚刚失败的题目”的要求。本轮从先前 DDGS/Bing 42 题批次 `20261008-ddgs-full-v1` 的 `results.json` 中机械筛选 `correct != true` 的 24 个 task ID，包括 2 个正常结束但答错、16 个失败、6 个审批暂停；不手挑题、不改标准答案、不按 badcase 定制提示词。24 题里有 22 题在基线中调用过 `web_search`，但这不代表它们的直接失败原因全是搜索。

## 运行前核对

- 基线原始现场：`D:\my-agent\workspace\public-benchmarks\gaia\20261008-ddgs-full-v1`。
- 基线 `manifest.selected_task_ids` 与 `results.cases[].task_id` 的顺序一致；24 个待重跑 ID 无重复。
- 现有 GAIA metadata 文件存在，SHA-256 与基线 manifest 一致。
- 模型仍为 `deepseek-v4-pro`；每题最多 12 轮、300 秒；Level 1、无附件；网络域 `*`，评测器只自动批准符合规则的 HTTPS 只读网页访问，不额外放行下载、HTTP 读取或通用命令。
- 仅将结构化搜索后端从 `ddgs_bing` 改为 `exa`。本机 Exa 密钥已通过真实 `/search` 与 `WebSearchTool.execute` 验证，不在本文记录密钥。
- 目标目录：`D:\my-agent\workspace\public-benchmarks\gaia\20261008-exa-failed-v1`，运行前不存在。

## 运行命令与完成情况

本轮仍使用本地 GAIA validation Level 1 无附件子集，不是官方 GAIA 全量成绩。运行器在每题完成后写入 `results.json`、`predictions.jsonl` 与该题独立事件库。选题是从基线 `results.json` 按原顺序筛出 `correct != true`，而不是人工挑题。实际命令等价于：

```powershell
$baseline = Get-Content -LiteralPath 'workspace/public-benchmarks/gaia/20261008-ddgs-full-v1/results.json' -Raw | ConvertFrom-Json
$taskIds = @($baseline.cases | Where-Object { $_.correct -ne $true } | ForEach-Object { $_.task_id })
$env:EXA_API_KEY = [Environment]::GetEnvironmentVariable('EXA_API_KEY', 'User')
$arguments = @(
  'run', '--env-file', '.env', '--extra', 'public-eval', 'python', '-m', 'scripts.run_gaia_eval',
  '--dataset-root', 'workspace/public-benchmarks/gaia/dataset',
  '--metadata', 'workspace/public-benchmarks/gaia/dataset/2023/validation/metadata.parquet',
  '--output-directory', 'workspace/public-benchmarks/gaia/20261008-exa-failed-v1',
  '--limit', '42', '--level', '1', '--without-attachments',
  '--provider', 'deepseek', '--model', 'deepseek-v4-pro',
  '--max-turns', '12', '--max-seconds', '300',
  '--network-domain', '*', '--web-search-backend', 'exa', '--approve-web-reads'
)
foreach ($taskId in $taskIds) { $arguments += @('--task-id', $taskId) }
uv @arguments
```

进程正常结束，终端汇总为 `{"selected":24,"correct":15,"paused":5,"harness_errors":0}`。manifest 记录开始于 2026-10-08 18:05:13（本机时间），24 题的 `duration_ms` 累计约 33.46 分钟。24 题中 **15 题正确、1 题正常结束但答错、3 题失败、5 题审批暂停**。该 24 题基线均未答对，本轮恢复正确 15 题，即 15/24（62.5%）；它不是新的 42 题完整实测成绩。若把未重跑的旧批次 18 题正确结果与这 15 题机械相加，会得到 33/42，但那是跨批次拼接值，不应标成同批准确率或官方成绩。

完整现场在 `D:\my-agent\workspace\public-benchmarks\gaia\20261008-exa-failed-v1`。一致性核查：manifest 选中 24 个 task ID、结果 24 条、预测 24 行、独立 `events.db` 24 份；新选题 ID 与基线未答对题 ID 按顺序完全一致。两轮元数据 SHA-256 同为 `d9141bad0081af438d1ee36d188c5197035dc22a01f64e3f2ee17e45469518e9`；模型、12 轮/300 秒、无附件、网络及审批参数相同，manifest 中主要显式差异为搜索后端 `ddgs_bing → exa`。两轮 manifest 的 `git_commit` 均为 `a186cba8fb059f48a4d83254a3fcd5a5b550616d`，但运行时有未提交代码，因此提交号并不能证明代码严格冻结。

| 原始文件 | SHA-256 |
| --- | --- |
| `manifest.json` | `AAF16605FC73C0F82AC79D82A4A0CD32992EE106F0074DB25259B6F6E61088DB` |
| `results.json` | `F40F2AB35FF11474FD5874EEF588F42D3C4F36A44AC40E4E99BC108327A50974` |
| `predictions.jsonl` | `1F9A305366A05399A5DCD9C4E750F783C59BDAB8FA44C045D19B2847404696FF` |

题目、标准答案、模型原始输出、网页内容和密钥均不复制到仓库报告；它们保留在本机 Git 忽略的原始现场中。

## 搜索链路：改善很明显，但不等于全部题目由搜索修好

在**同一 24 题子集**上，旧 DDGS/Bing 批次有 71 次 `web_search` 调用、59 次工具失败；Exa 本轮有 61 次调用、**1 次 `TimeoutError`**。Exa 的其余 60 次均产生 `tool.completed`，每次都有至少一个 `source.discovered`，合计发现 296 个来源。32 次成功搜索的较大结果被工具结果管理机制外置，事件中标记 `recoverable=true`，总原始大小 292,134 字节；不能把这些外置包装误认成空搜索结果。另有 28 次搜索结果直接内联。

15 题新答对中，14 题有 Exa 搜索来源，9 题在搜索命中后又提出了与命中 URL 完全一致的 `web_fetch` / `browser_render` 读取请求；另 1 题未搜索、首轮直接答对。因此，新服务确实显著恢复了可用的外部证据，且部分正确答案有“搜索命中 → 打开命中”的可见链路；**这仍不是 15 题都由 Exa 因果带来的证据**。搜索来源与最终答案是否语义一致，还需逐题内容审查；单次模型采样、外部网页变化、运行时未冻结代码也会影响结果。

## 逐题对照

下表按基线结果原顺序列出。搜索列是新批次 `web_search` 的“调用/工具失败”；“打开命中”是新批次随后请求读取与搜索命中 URL 完全一致的次数，表示可见证据链，不保证网页读取成功或最终答案正确。完整 task ID、每步事件和答案评分见原始现场。

| task ID 前缀 | 旧终态 → 新终态 | 搜索 | 打开命中 | 新终态备注 |
| --- | --- | ---: | ---: | --- |
| `23dd907f` | 暂停 → 正确 | 3/0 | 1 | 4 轮完成 |
| `305ac316` | 超时失败 → 正确 | 4/0 | 3 | 5 轮完成 |
| `3cef3a44` | 答错 → 正确 | 0/0 | 0 | 首轮无搜索答对；不能归因于 Exa |
| `3f57289b` | 答错 → 正确 | 2/0 | 3 | 4 轮完成 |
| `46719c30` | 失败 → 失败 | 6/1 | 3 | 最终输出伪工具调用文本 |
| `4b6bb5f7` | 超时失败 → 暂停 | 2/0 | 1 | `web_download` 待批 |
| `5188369a` | 暂停 → 正确 | 3/0 | 2 | 5 轮完成 |
| `5d0080cb` | 暂停 → 正确 | 2/0 | 0 | 2 轮完成 |
| `72e110e7` | 供应商错误 → 正确 | 2/0 | 1 | 供应商调用本轮未中断 |
| `7673d772` | 供应商错误 → 暂停 | 4/0 | 2 | `web_download` 待批 |
| `840bfca7` | 超时失败 → 正确 | 6/0 | 1 | 6 轮完成 |
| `8e867cd7` | 失败 → 正确 | 1/0 | 2 | 12 轮完成 |
| `935e2cff` | 失败 → 失败 | 3/0 | 0 | 300 秒墙钟耗尽 |
| `9d191bce` | 暂停 → 正确 | 1/0 | 0 | 2 轮完成 |
| `a0c07678` | 失败 → 正确 | 4/0 | 2 | 4 轮完成 |
| `b816bfce` | 暂停 → 暂停 | 1/0 | 1 | `web_download` 待批 |
| `bda648d7` | 失败 → 正确 | 1/0 | 0 | 2 轮完成 |
| `c365c1c7` | 超时失败 → 正确 | 2/0 | 0 | 2 轮完成 |
| `cabe07ed` | 超时失败 → 正确 | 3/0 | 1 | 8 轮完成 |
| `d0633230` | 失败 → 失败 | 2/0 | 1 | 最终输出伪工具调用文本 |
| `dc22a632` | 超时失败 → 正确 | 6/0 | 0 | 4 轮完成 |
| `e142056d` | 暂停 → 暂停 | 1/0 | 0 | `run_command` 待批 |
| `e1fc63a2` | 超时失败 → 答错 | 2/0 | 0 | 正常输出答案，但评分不正确 |
| `ec09fa32` | 超时失败 → 暂停 | 0/0 | 0 | `run_command` 待批；与搜索无关 |

剩余 9 题未答对的终态是互斥的：5 题待批（3 个 `web_download`、2 个 `run_command`），2 题终局伪工具调用，1 题 300 秒耗尽，1 题正常答错。可见搜索超时从 59 次降到 1 次后，**权限、终局协议、时间预算和事实核对**依然是独立瓶颈。评测器没有放宽下载或通用命令的审批规则，也没有把暂停题硬计为答错。

## 复核方法与结论边界

```powershell
uv run python -m scripts.audit_gaia_runs workspace/public-benchmarks/gaia/20261008-exa-failed-v1
uv run python -m scripts.inspect_gaia_reliability workspace/public-benchmarks/gaia/20261008-exa-failed-v1 --task-id <完整 task ID>
```

可在每题事件库只读查询 `tool.proposed`、`tool.completed` / `tool.failed`、`source.discovered`、`source.read` 和终态事件以复算搜索次数、来源和后续读取。运行结束后文件哈希见上表。可下的结论是：**Exa 把本次子集的结构化搜索从明显不可靠变为基本可用，并伴随 15/24 个旧未答对题恢复正确**。不可下的结论是“Exa 单独使 GAIA 全量正确率达到 33/42”或“剩余问题都由搜索导致”。若要测量独立因果效应，还需冻结代码与模型条件，对同题重复运行或做受控消融。
