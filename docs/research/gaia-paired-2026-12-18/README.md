# 同一个 DeepSeek 模型，四套 Agent 的 GAIA 读表实测

2026 年 12 月 18 日 · [交互对比](comparison.html) · [逐题分数与用量](per-task.csv) · [方法与限制](method.md) · [复核脚本](runner/README.md)

**四套 Agent 都答对了 10 题。Pi 的输入 token 每题最少，计入输出后有 9 题总量最少。** my-agent 的总量排第二，比 OpenClaw 少 19.2%，比 Hermes 少 46.1%。Pi 是在前三套完成后，按相同输入清单补跑的。

从 [GAIA 2023 验证集](https://huggingface.co/datasets/gaia-benchmark/GAIA) 中取全部 Level 1、2 的 Excel 附件题。10 题共用 7 份不同的表格。统一导出坐标、数值和底色，四套 Agent 各自用唯一的原生读文件工具作答。每题每组只计第一次，模型均由 DeepSeek 官方 API 返回 deepseek-flash，high。仓库评分器和 [GAIA 参考评分器](https://huggingface.co/spaces/gaia-benchmark/leaderboard/blob/main/scorer.py) 对 40 份作答判定一致。

## 主比较

| Agent | 正确 | 成功响应 | 输入 token | 输出 token | 总 token | 单题 API 耗时中位数 | 单题进程耗时中位数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Pi Coding Agent 1.10.0 | 10/10 | 20 | 30,598 | 10,542 | 41,140 | 10.32 秒 | 10.84 秒 |
| my-agent | 10/10 | 21 | 50,134 | 10,778 | 60,912 | 3.13 秒 | 10.04 秒 |
| OpenClaw | 10/10 | 20 | 63,388 | 12,026 | 75,414 | 3.24 秒 | 75.40 秒 |
| Hermes | 10/10 | 22 | 96,604 | 16,363 | 112,967 | 2.80 秒 | 22.20 秒 |

- **输入差距在首次读表之前就出现了。** 10 道题首轮输入相加，Pi 用了 10,543 token，my-agent 用了 18,835，OpenClaw 用了 27,047，Hermes 用了 37,629。my-agent 使用 Responses 接口，其他三套使用 Chat Completions，系统提示和工具定义各不相同。
- **Pi 比 my-agent 少用 32.5% 的总 token。** 两者相差 19,772 token，其中 19,536 来自输入。唯一例外是第 36 行，Pi 的输出比 my-agent 多 2,393 token，抵消了输入上的节省，总量反而多 943。
- **缓存会影响费用。** Pi 的输入比 my-agent 少 39.0%，但去掉缓存命中后，Pi 还有 17,158 个输入 token，my-agent 为 11,990 个。不同批次的缓存条件可能不同，不能按总 token 降幅推算账单。
- **Pi 有两次连接超时。** 第 5 和第 88 行均在本次作答内自动重试成功。22 次尝试中有 20 次返回用量，另两次共等待 43.05 秒，已计入耗时。OpenClaw 和 Pi 使用独立 CLI，另两套使用 Python 接口。每题重启进程，耗时不宜外推到常驻服务。

## 两项复查

另见 [Token 差距拆解](token-breakdown.md)，包含对首轮输入、读表后增量、额外请求及输出的分项核算。

**去掉最费输出的网格题会怎样？** 第 94 行，Hermes 有一次请求输出用满 8,192 token，之后又请求一次，整题输出 12,869 token。去掉该题后，另外 9 题 Pi 的输入依然最少，合计 26,770 token。my-agent 的输入仍比 OpenClaw 少 20.7%、比 Hermes 少 45.3%。但输出比 Hermes 多了 29.9%，累计 API 用时也比 Hermes 长 18.5%。没有稳定的输出或推理速度优势。

**my-agent 的系统提示词会不会影响结论？** 早期精简对照漏载了产品核心提示词，输入只有 22,288 token。判分前已固定改用完整加载 system-v23 后重跑的整组 10 题。精简组也答对 10 题，单独列在[对照记录](lean-control.json)中，未替代主表中的任何一题。

## 可以对外讲到哪一步

> 用同一个 DeepSeek 模型做 10 道 GAIA 读表题，四套 Agent 都答对了。我们比 OpenClaw 和 Hermes 省 token，Pi 又比我们省了约三分之一。这个差距主要出在每次请求带给模型多少上下文。至于遇到工具报错、信息被裁掉时谁能更好地完成任务，这轮还看不出来。

这些任务只需读文件，未覆盖此前讨论的 404 换源、MCP 报错和长历史压缩。下一步要判断这些设计对成功率的影响，应对同一任务同时记录工具原始返回、模型可见证据和最终答案，再在同一框架内切换单条处理规则，控制其他因素。

[逐次请求记录](requests.json) · [汇总与去除单题后的统计](summary.json) · [版本与源码指纹](versions.json) · [任务清单](manifest.json)
