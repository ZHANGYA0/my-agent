# 全题集评测结果汇总

核对日期：2026-11-09。以下是 my-agent 已保存的本地评测记录，不是官方榜单成绩，也不代表当前 HEAD 已重新完成全量评测。本次只做离线核对，没有调用模型或重跑任务。

## 历史最佳成绩

| 评测范围 | 历史通过题数 | 通过覆盖率 | 未通过 / 未判分 |
| --- | ---: | ---: | --- |
| **GAIA validation 全题集** | **148 / 165** | **89.70%** | 17 未通过 |
| GAIA Level 1 | 53 / 53 | 100.00% | 0 |
| GAIA Level 2 | 76 / 86 | 88.37% | 10 未通过 |
| GAIA Level 3 | 19 / 26 | 73.08% | 7 未通过 |
| **Terminal-Bench 2.1 全题集** | **83 / 89** | **93.26%** | 5 未通过、1 未判分 |

统计方式：每题取保留记录中的历史最佳，覆盖完整题集；来源包含不同批次、配置和预算，不能解释为一次全量实跑。GAIA 只纳入原题运行，不纳入改写题面或人工提示后的诊断；已确认受公开答案污染的 ScienceDirect、背景墓碑两条严格匹配记录不计为有效通过。其他早期公开联网记录仍有污染风险，表格不构成无污染能力认证。Terminal-Bench 的通过包含下文单列的 5 项原产物复验。

GAIA 的 165 题逐题状态和对应证据来自结果清单中的 `gaia.historical_best`，按 19 份原题运行记录核验。L1 53/53 表示每题历史上均有过通过记录；[当前复核总览](gaia-unpassed-overview-2026-10-18.md)仍保留总统出生城市等题后续失败或争议，历史最佳不代表最新一次表现。

## GAIA：单批成绩与分批覆盖

数据范围为 GAIA 2023 validation，Level 1/2/3 共 53/86/26 题，包含附件。不同等级、预算、Provider 与代码快照分别报告，不将多个批次相加包装成一次 165 题正确率。

| 范围 | 已核验结果 | 模型 / Provider | 每题预算 | 记录 |
| --- | --- | --- | --- | --- |
| L1 完整单批最佳（并列之一） | **48/53，90.57%**；52 completed、1 failed | deepseek-v4.1-flash / volcengine | 20 轮、300 秒 | `20261009-full-53-v7` |
| L1 并列最佳，另一代码快照 | **48/53，90.57%**；51 completed、2 failed | deepseek-v4.1-flash / volcengine | 20 轮、600 秒 | `20261009-full-53-image-anchor-600-v1` |
| L2 完整单批 | **65/86，75.58%**；86 completed | deepseek-v4.1-flash / volcengine | 20 轮、600 秒 | `20261009-volcengine-v41flash-level2-full-v1` |
| L3 后续 22 题单批 | **16/22，72.73%**；22 completed | deepseek-v4.1-flash / deepseek | 200 轮、18000 秒 | `20261013-l3-deepseek-remaining22-v1` |
| L3 分批覆盖全部 26 题 | **19 曾通过、7 未通过** | 多批次、Provider 与快照不同 | 按各次 manifest | 前期 3 题通过 + 后续 22 题 + PubChem 独立原题运行 |

L1 v7 的搜索泄漏启发式标记了 7 道原始正确题，部分来源直接包含公开基准答案。因此 48/53 必须标为**公开联网原始成绩**，不能作为严格无污染能力分数；另外一个并列批次也未获无污染认证。没有删除原题或改写历史分数。completed 也不等于答对，L2 的 86 completed 中只有 65 道严格通过。

后续还有原题定向通过及争议复核，它们没有形成新的同版本完整批次。不能把已关闭能力问题、人工提示后答对或改写题面后答对换成严格通过。当前待复核事项参见 [GAIA 未通过题总览](gaia-unpassed-overview-2026-10-18.md)，原单批证据见 [L1 可靠性复验](gaia-level1-full-reliability-2026-10-09.md)、[L2 能力验证](gaia-level2-capability-2026-10-09.md)、[L3 分批结果](gaia-level3-deepseek-2026-10-13.md)。

## Terminal-Bench 2.1：逐题历史最佳

截至已保存的 2026-11-05 正式结果，89 题的逐题历史最佳为：**83 通过、5 未通过、1 未判分**。83/89 为 **93.26% 的历史通过覆盖率**，不是单版本、单批次或单次尝试的准确率。

原 2026-11-01 汇总为 82/6/1。11 月 5 日 `sam-cell-seg` 独立正式重跑获得官方 reward=1、原测试 9/9 通过，因此新增一项历史通过，更新为 83/5/1。Agent 自然完成，用时 3702.12 秒，验证器用时 418.09 秒；各 7200 秒预算保持。它与此前仅复验旧产物的记录分开保存。

83 项通过证据包含：68 项历史原尝试、10 项独立正式 Agent 尝试、**5 项仅对原产物进行的验证器复验**。这 5 项是 `caffe-cifar-10`、`regex-chess`、`schemelike-metacircular-eval`、`sqlite-db-truncate`、`tune-mjcf`，不能表述为新增 Agent 自主通过。历史 reward 与当时超时、环境准备及原始异常条件均保留，不因本次汇总而改写。

| 当前历史最佳未通过 / 未判分 | 状态 |
| --- | --- |
| `filter-js-from-html` | 历史最佳 reward=0；最新复测仍未整题通过 |
| `make-doom-for-mips` | 历史最佳 reward=0；11/05 新尝试未判分，不能抹掉旧记录或将新 null 改为 0 |
| `pytorch-model-cli` | 历史最佳 reward=0；11/05 正式测试 5/6、reward=0 |
| `raman-fitting` | 历史最佳 reward=0；11/05 正式测试 2/3、reward=0 |
| `torch-pipeline-parallelism` | 历史最佳 reward=0；11/05 正式 pytest 2/4、reward=0 |
| `pytorch-model-recovery` | 历史最佳未判分，按用户要求排除后续修复；总题数仍保留 89 |

本地源记录（下列目录被 Git 忽略，不随仓库分发）：

- `workspace/public-benchmarks/terminal-bench/20261101-best-known-status-readonly-v1/best-known-status.json`：原 89 题历史最佳台账。
- `workspace/public-benchmarks/terminal-bench/20261105-six-case-single-change-v1/round-review-v6.md`：后续六题复盘，开头沿用的 82/6/1 尚未计入其正文新增的 SAM 正式通过；本次摘要已按原始结果更新。
- `workspace/public-benchmarks/terminal-bench/20261105-sam-formal-v1/tasks/sam-cell-seg/jobs/trial/sam-cell-seg__wq3TuPT/result.json`：SAM 独立正式通过。
- `workspace/public-benchmarks/terminal-bench/20261105-single-formal-sam-v1/formal-terminal-summary.json`：SAM 耗时、测试项数、结果哈希及旧尝试对照。

## 随仓库保留的证据

[结构化结果清单](benchmark-results-2026-11-09.json)保存 GAIA 全 165 题历史最佳对应的逐题 ID、状态、原始正确性及证据运行，19 份来源运行的配置与代码指纹，原始单批成绩，以及 Terminal-Bench 全 89 题的历史最佳和证据类型。L3 26 题分批覆盖单独记录。来源文件记录仓库相对路径与 SHA-256，便于持有本地现场时核验；摘要本身不能代替完整轨迹或重现运行。

原始题面、标准答案、附件、模型请求和事件库继续保留在被 Git 忽略的 `workspace/`，本次不纳入提交。结果清单不包含这些内容或凭据，也没有改动原始评测记录。
