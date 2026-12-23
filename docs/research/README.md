# Agent 设计与对比实验

最新的[火山引擎 50 题配对复测](long50-2026-12-20/semantic-recovery-full/README.md)中，My-Agent 通过数从 32 增至 33。两道退化题的[重复测试和交卷前回放](long50-2026-12-20/semantic-recovery-full/recheck.md)单独统计。此前直连 DeepSeek 的[工具摘要复测](long50-2026-12-20/full-digest/README.md)和[四套 Agent 基线](long50-2026-12-20/README.md)沿用原始成绩。

| 想了解的问题 | 记录 |
| --- | --- |
| 为什么做自己的 Agent？ | [设计问答](agent-design-dialogue.md) |
| 框架代替模型做了哪些判断？ | [实现与反例](agent-decisions-2026-12-17/README.md) |
| Hermes 和 OpenClaw 如何处理成功、报错与压缩后的工具结果？ | [源码版本与实验记录](tool-results-hermes-openclaw-2026-12-17/README.md) |
| 同一模型做短任务，用量有什么差异？ | [GAIA 读表 10 题](gaia-paired-2026-12-18/README.md) |
| 单次输出达到上限后还能继续吗？ | [多页阅读 8 题](long-paired-2026-12-20/README.md) |
| 如何区分工具回读和对话摘要的作用？ | [上下文压缩对照](compact-paired-2026-12-20/README.md) |
| 近期工具原文保护从一轮扩大到三轮后，有哪些变化？ | [S36、S473、S61 复测](long50-2026-12-20/three-cycles/README.md) |

各组实验的题集、版本与评分条件不同，请按各报告所列的方法解读。历史版本的结果不能直接代表后续版本。文中的 `workspace/` 路径指向本地实验记录，仓库只收录报告、所列数据和复核脚本。
