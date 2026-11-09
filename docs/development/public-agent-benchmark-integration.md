# 公开 Agent 基准接入记录

> 当前成绩入口：[GAIA 与 Terminal-Bench 已核验结果](benchmark-results-2026-11-09.md)。下文按时间保留早期接入过程，不能将其中首次试跑结果当作最新最佳成绩。

> 2026-10-07。此记录区分「接入代码已验证」「官方 validation 本地子集试跑」与「官方榜单成绩」；本项目目前只有前两者。

## 选择与边界

第一阶段选 [GAIA](https://huggingface.co/datasets/gaia-benchmark/GAIA) validation 的少量 Level 1、无附件题，检验通用问题、网页资料和工具使用；第二阶段选 [Terminal-Bench](https://github.com/harbor-framework/terminal-bench) 的固定少量任务，检验终端操作与可执行结果。两者都只作为**内部选定子集**，不与官方全量榜单分数直接比较。

已有 `tests/evals/` 与 30 条真实任务集是项目自编回归，不能称为 GAIA 或 Terminal-Bench 成绩。公开题目通过同一 Agent Runtime 运行，结果要按完成、正确、暂停审批、运行器错误分别统计，而不只看最终回答是否包含关键词。

## GAIA：已实现的本地接入

2026-10-11 预算更新：后续 GAIA 评测默认每题最多 **200 轮、1800 秒（30 分钟）**，
可用 `--max-turns` / `--max-seconds` 显式覆盖。Settings、持久化 RunBudget 和 API 请求预算
均接受最多 200 轮；日常 Agent 默认预算未在本轮更改。此修改不影响历史运行的预算或评分。
单次模型调用超时、最终回答预留机制和工具输出大小限制均保持原状。

- `src/my_agent/evals/gaia.py` 读取本地 validation 元数据（旧版 JSONL 或新版 Parquet），验证任务 ID、答案、附件路径，并按任务 ID 稳定排序后选题。含附件评测还会确认文件存在；`--without-attachments` 可只下载元数据做首轮文本子集。Parquet 依赖 `public-eval` 可选安装组中的 `pyarrow`。
- `scripts/run_gaia_eval.py` 为每题创建独立工作区与 SQLite 事件库，通过正式组合根启动 Agent。附件只复制给该题；标准答案从不进入模型提示。默认最多 5 题，不自动批准需要审批的工具动作。显式传入 `--approve-web-reads` 时，评测器仅核对并批准 HTTPS `web_fetch`/`browser_render` 的具体只读调用；命令、下载、写入和其他动作仍暂停。这是**评测专用策略**，不修改日常 Agent 的 R2 审批规则。暂停会作为暂停记录，而非假装完成。
- 末行要求 `FINAL ANSWER:`，按 [GAIA 官方评分规则](https://huggingface.co/spaces/gaia-benchmark/leaderboard/blob/main/scorer.py)所述的数字、列表、字符串归一化进行本地判分。输出 `manifest.json`、逐题 `results.json`、`predictions.jsonl` 和每题事件库；清单记录元数据 SHA-256、选题 ID、模型、预算、Git 提交。**这是本地兼容评分，不宣称官方榜单认证。**
- 默认输出目录位于 Git 忽略的 `workspace/public-benchmarks/gaia/`。不要将受限数据、题目、附件或事件库提交到公开仓库；GAIA 数据卡要求接受访问条件并限制再分发。

本机已经用合成 JSONL 跑通正式 Agent 组合根和报告链路，并用合成 Parquet 走通预检；`demo` Provider 只验证接入，不测模型能力。单元测试还覆盖稳定选题、附件安全和答案规则。未使用自造题产生「GAIA 通过率」。

取得 GAIA 访问资格、在本机登录 Hugging Face、把 validation 快照下载到工作区之外后，可先做不调用模型的预检：

```powershell
.venv\Scripts\python.exe scripts\run_gaia_eval.py `
  --dataset-root D:\gaia-snapshot `
  --metadata D:\gaia-snapshot\2023\validation\metadata.parquet `
  --level 1 --without-attachments --limit 5 --dry-run
```

真实运行去掉 `--dry-run`，确保 Provider 凭据已注入进程环境。若使用 Parquet，先在评测环境安装可选依赖：`uv sync --extra dev --extra public-eval`。如果网页搜索端点未配置，依赖搜索的题目会真实暴露能力缺口，不得通过提示中泄漏答案或改写题目来提高分数。`--network-domain '*'` 仅对评测进程开放公共网络目标，底层私网地址拦截仍生效；是否使用及网页审批策略都写入 manifest。正式比较须固定任务 ID、模型、预算和工具配置，重复运行，并按 `correct / selected` 同时报失败类型。

## Terminal-Bench：未运行的环境依赖

Terminal-Bench 使用 [Harbor 官方 harness](https://github.com/harbor-framework/harbor)，任务有独立环境和验证器。要测**本项目 Agent**，还需 Harbor 自定义 Agent 适配器，把 Agent 的命令工具转到 Harbor 容器；直接让 Harbor 跑其他内置 Agent 不构成本项目成绩，也不能把任务说明拿到宿主机随意执行再称为 Terminal-Bench。

本机 Docker CLI 存在，但 Linux daemon 未运行；Harbor 也未安装。当前没有可验证的容器执行路径，因此未下载大批任务、未自动启动容器、未给出 Terminal-Bench 分数。后续应先启用 Docker，选定 Harbor/Terminal-Bench 的固定版本和任务 ID，验证官方 oracle 在本机可通过，再实现并验收自定义 Agent 适配器与结果记录。为安全与可比性，模型产生的终端命令只能作用于该任务的隔离容器；任何为无人值守评测而自动确认命令的策略，都必须在报告中标明与日常审批策略不同。

## 当前验证与待办

2026-10-07 补充：本机通过 Hugging Face 浏览器设备授权登录成功；随后实际请求 `2023/validation/metadata.parquet`，服务端返回 `Access denied. Dataset 'gaia-benchmark/GAIA' requires approval.`。因此账号登录与 GAIA 数据集授权是两道独立门槛。此时仍未下载受限数据，也未运行官方样例；需由用户在数据集页面申请/同意访问条件，批准后再重试下载。访问令牌只保存在本机 Hugging Face 凭据缓存，不写入仓库或评测报告。

2026-10-07 再补充：用户同意访问条件后，官方 validation 元数据下载成功（SHA-256 见运行清单）。该快照共 165 题，Level 1/2/3 分别为 53/86/26 题；其中 127 题无附件，Level 1 无附件 42 题。当前 `--limit 5` 只用于固定小样本接入验证，并非 GAIA 的题量。前两轮试跑均有 3 题完成且答对、2 题进入网页读取审批；第一轮人工审批时超过 180 秒 wall-time 预算，第二轮发现默认外部域名白名单为空，即便批准也被工具拒绝。因此这些运行不能作为完整 5 题能力分数。第三轮显式记录开放公共网页的评测配置并启动，但进程中断，只写入 3 题记录；仍未形成可报告的最终子集成绩。受限题目、答案和事件库均保留在 Git 忽略的工作区。

2026-10-07 完整试跑：对官方 validation 的全部 **42 道 Level 1 无附件题**，用 `deepseek-v4-pro`、每题最多 12 轮/300 秒、`--network-domain '*' --approve-web-reads` 运行。42 个清单 ID、结果 ID 与预测 ID 顺序完全一致，**0 个评测器错误**。结果为 **8 正确、1 完成但答错、23 运行失败、10 审批暂停**，即此配置下 `correct / selected = 8/42 = 19.0%`；这是本地子集结果，不是官方榜单分数，也不宜解释为模型独立能力。10 个暂停具体为 `run_command` 8、`web_download` 1、HTTP `web_fetch` 1，评测器未代为批准。23 个运行失败按最终事件分为上下文窗口耗尽 12、轮数耗尽 6、模型流式响应未完成 4、单题时间耗尽 1。12 个上下文窗口失败均伴随摘要压缩失败：模型返回缺失工具结果错误 6、无文本 3、摘要 JSON 解析失败 3。这是优先修复的可靠性问题。总计记录约 103.5 万输入 token、8.8 万输出 token、逐题耗时合计约 56.7 分钟、113 次经评测器核对的只读网页审批。完整证据在 Git 忽略的 `workspace/public-benchmarks/gaia/20261007T140836Z/`；本轮代码尚未提交，因此 manifest 的 Git commit 不能单独重建工作树，后续正式对比需固定代码快照。

本轮本地验证：GAIA 接入专项测试 **7 通过**（含真实 Parquet 编解码、`demo` Provider 端到端烟测和评测专用网页审批边界）；后端全量 **347 通过、9 跳过**；Ruff、Pyright、`uv lock --check` 与 `git diff --check` 通过。Docker `info` 仍不能连接 Linux daemon；本机只找到 Docker CLI，未找到运行中的 Docker Desktop 服务。Hugging Face 登录及 GAIA 访问已在 2026-10-07 完成；Terminal-Bench 官方任务尚未运行。

| 项目 | 状态 |
| --- | --- |
| GAIA 本地元数据、评分与正式 Agent 运行链路 | 合成数据验证通过；官方 42 题子集整轮无评测器错误 |
| GAIA 官方 validation 子集真实模型成绩 | Level 1 无附件 42 题：8 正确、1 答错、23 运行失败、10 审批暂停；非官方榜单成绩 |
| Terminal-Bench 官方任务运行 | 等待 Docker daemon 与 Harbor 环境 |
| Terminal-Bench 自定义 Agent 适配器 | 尚未实现；不能声称接入完成 |

评测报告必须保留数据版本、任务 ID、模型、提示与工具配置、预算、成功率、暂停/错误、token 与耗时。小样本可用于诊断，不应解释为整体 Agent 能力排名。
