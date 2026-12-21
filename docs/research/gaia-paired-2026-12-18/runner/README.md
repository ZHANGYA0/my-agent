# 如何复核

这次评测把每个 Agent 作为独立进程启动。运行环境在仓库的 workspace 下，评测脚本在本目录。公开报告只含运行统计、题号、任务 ID 和哈希，不含归属受限的原始题目、附件、标准答案或作答正文。

## 复查已有批次

使用仓库 Python 环境，当前工作区已有本次原始作答和官方下载的评分脚本。以下操作不调用模型。

```powershell
$dir = 'docs/research/gaia-paired-2026-12-18/runner'
$python = '.\.venv\Scripts\python.exe'
& $python -X utf8 "$dir/bench.py" grade
& $python -X utf8 "$dir/verify.py"
& $python -X utf8 "$dir/report.py"
```

- 默认现场目录为 `workspace/paired-bench-20261218`。未带系统提示词的早期对照在 `first/my-agent-*.json`，主比较使用 `core/my-agent-*.json`，其他三组使用 `first/hermes-*.json`、`first/openclaw-*.json` 和 `first/pi-*.json`。每题一份文件，主结果不会从对照组补分。
- 评分前，程序会按原筛选重新生成输入哈希并对比清单。每个任务只使用最终文本，去掉两端空白，按照 [GAIA 计分逻辑](../../../../src/my_agent/evals/gaia.py#L127) 评分。复查使用下载的 [GAIA 评分器](https://huggingface.co/spaces/gaia-benchmark/leaderboard/blob/main/scorer.py)，仅接受已检查过的文件哈希。
- 在原目录设置 `$env:PAIRED_VARIANT='lean'` 后运行 `grade` 可导出单独的 lean-scores.json。默认组与对照组的 OpenClaw、Hermes 和 Pi 记录相同。复查完可用 `Remove-Item Env:PAIRED_VARIANT` 恢复默认组。
- `report.py` 输出到现场目录下的 report 文件夹。它会核对每题模型、工具名称、请求次数和返回状态。Pi 补跑遇到的连接超时按请求尝试和耗时记录，未返回的 token 不作推算。如果未来批次出现超时、未读文件或服务报错，先用 grade 看包含失败样本的分母，再复查 report 指出的异常，不要删除失败样本。

## 从新目录复跑

此流程会消耗 DeepSeek API 额度。需要 Windows x64、Git for Windows、Node/npm、uv，以及项目 Python 环境和 pyarrow、openpyxl、openai、httpx、python-dotenv。DeepSeek 密钥从 MY_AGENT_DEEPSEEK_API_KEY 环境变量或本地 .env 获取。请使用获准访问的 [GAIA 数据集](https://huggingface.co/datasets/gaia-benchmark/GAIA)，保留 `workspace/public-benchmarks/gaia/dataset/2023/validation/metadata.parquet` 与同目录附件。脚本不会下载题库。

```powershell
$env:PAIRED_RUN = 'paired-gaia-reproduction-01'
$env:HERMES_GIT_BASH_PATH = 'D:\Program Files\Git\bin\bash.exe'
$dir = 'docs/research/gaia-paired-2026-12-18/runner'
$python = '.\.venv\Scripts\python.exe'
$base = "workspace/$env:PAIRED_RUN"
$rev = '5b65d74cc6a5ae49e7a063126c0c5c793f9a845b'
New-Item -ItemType Directory -Path "$base/oc","$base/pi" -Force
git clone --no-checkout --filter=blob:none https://github.com/NousResearch/hermes-agent.git "$base/hermes"
git -C "$base/hermes" checkout --detach $rev
uv venv "$base/hstable" --python 3.14.11
'Pillow==13.0.0' | Set-Content "$base/h-override.txt"
uv pip install --python "$base/hstable/Scripts/python.exe" -r "$base/hermes/pyproject.toml" --overrides "$base/h-override.txt"
npm install --prefix "$base/oc" --ignore-scripts --no-audit --no-fund --omit=optional node-win-x64@24.16.0 openclaw@2026.12.14 @openclaw/fs-safe-win32-x64-msvc@0.28.2
npm install --prefix "$base/pi" --ignore-scripts --no-audit --no-fund --save-exact @earendil-works/pi-coding-agent@1.10.0
Invoke-WebRequest 'https://huggingface.co/spaces/gaia-benchmark/leaderboard/raw/main/scorer.py' -OutFile "$base/reference_scorer.py"
& $python -X utf8 "$dir/bench.py" prepare
& $python -X utf8 "$dir/bench.py" toy
& $python -X utf8 "$dir/bench.py" run
& $python -X utf8 "$dir/bench.py" grade
& $python -X utf8 "$dir/verify.py"
& $python -X utf8 "$dir/report.py"
```

Hermes 安装时的 Pillow 版本沿用上游 pyproject.toml 的 override。原现场通过 codeload 获取同一提交的运行时代码，省去了测试、文档、静态站点等目录。OpenClaw 的启动器可能自动选择 PATH 上更高补丁版本的 Node。运行时工具限定为读文件，模型未获命令行、搜索或网络工具。测试使用独立工作目录和临时状态，不构成系统级安全沙箱。

每个 Agent 按固定顺序执行，默认可同时运行三组。也可在 run 之后追加 my-agent、hermes、openclaw 或 pi 之一单独运行。对已保存结果的题目直接跳过，已创建 .started 且无记录的中断任务不自动重试。原现场的前三组分时启动并有重叠，Pi 在原三组完成后独立补跑。Pi 与 OpenClaw 共用 oc 目录中的 Node 启动程序。模型版本、机器负载和缓存命中会变化，不保证相同得分或耗时。

评测程序不会把数据集答案加入提示。调用通过只监听本机的计量转发器直达 api.deepseek.com，请求限制为 deepseek-flash、high、每次最多 8192 输出 token，保持各 Agent 的消息与读文件工具格式。工作进程拿到的是临时转发器凭证。统计包括所有实际发出的模型请求，正文和模型最终输出只留在本地现场。
