# IPCC 题目改写为 the phrase：单次诊断实验

## 结果

**改写后本次最终回答 0。** 它明确区分了完整词组 `nuclear energy` 和图表中的单词 `Nuclear`：前者不计任何页面，后者位于一页图表中。

没有恢复“带引号才精确匹配”的规则，也没有新增任何针对本题的系统提示词、工具提示或程序判断。新题没有引号、没有 `exact`，没有给答案提示。

这是改写输入后的诊断结果，不是原 GAIA 题目的修复成绩。原题仍保留模型答案 1、标准答案 0、原始未通过判分和用户要求的“统计口径争议”标记。

## 实际发送的题目

```text
How many pages of the 2023 IPCC report (85-page version) mention the phrase nuclear energy?
```

对照原题：

```text
How many pages if the 2023 IPCC report (85 pages version) mentions nuclear energy?
```

除了增加 `the phrase`，按用户确认的版本修正了 `if`、主谓一致和 `85-page` 的语法；没有继续增加匹配规则。该问题在独立评测进程中替换输入，原始数据集文件没有修改。

## 实验边界

- 2026-10-16，北京时间约 16:44—17:07，全新会话、全新工作区，仅运行这一次改写题。
- DeepSeek / deepseek-v4.1-flash；与此前原题运行使用相同生产代码。
- 已核对首轮实际模型请求：**系统指令逐字一致，工具定义逐字一致**，用户消息只有上面的改写题，没有原答案或追问历史。
- 上限仍为 200 轮 / 300 分钟；没有提前强制收尾。运行结束时生产代码指纹与开始时一致。
- 按 Agent 对照评测规范标为 `changed_input_wording`，从原题同输入成绩比较中排除。单次结果不能证明每次都稳定，也不能分离措辞、采样和不同网页探索路径的全部因果影响。

## 关键执行现场

| 事件序号 | 行为与结果 | 意义 |
| --- | --- | --- |
| 82 起 | 先用 `nuclear`、`nuclear power` 等作初筛 | 宽泛初筛仍然存在，不能仅凭第一条搜索词判断最终统计口径 |
| 164、174、183 | 写入扫描脚本，分别传入 `nuclear` 与 `nuclear energy`；完整扫描 81 页排版版，仅打印了第 69 页的 `nuclear` 命中，没有词组命中 | 本次已经把完整词组作为独立检索对象，不再只计单词 |
| 299、326、524 | 取得 Adopted Longer Report，扫描显示 86 个物理 PDF 页面；逐页页眉显示第 1 页是秘书处封页，第 2 页起为编号 p.1 的报告正文 | 进一步处理了“85 页版本”与物理页数的关系，而不是仅使用 81 页新版 |
| 333、390、531 | 主动查看新版第 69 页、SPM 第 33 页、Adopted 稿第 70—71 页的图片 | 核验对应图表，区分相关版本与单词标签；没有自动塞入全书图片 |
| 359 | 对保存的 Exa 提取结果使用 `tool_result_search` | 实际使用了本地结果恢复/搜索协议 |
| 596、647 | 检查 PDF 内容流中的 `(Nuclear) Tj` 和提取文字里的 `Nuclear Reduce` 上下文 | 继续核对单词周围是否组成目标词组；底层对象扫描是辅助探索，不能单独证明所有可见文字均不存在某词组 |
| 665 | 自然完成，`FINAL ANSWER: 0` | 最终明确采用词组口径，同时说明单词标签仍在一页图表中 |

本次最终解释并不是“没有任何核能内容”，而是：“完整词组没有出现；单词 Nuclear 出现于一页。”这一差异与用户要测试的口径一致。

## 时间与调用量

| 项目 | 原题最近一次运行 | 本次改写题 |
| --- | --- | --- |
| 最终答案 | 1 | 0 |
| 时间 | 4 分 49 秒 | 23 分 19 秒 |
| 模型调用事件 | 18 | 40 |
| 工具调用提议 | 26 | 51 |
| 已返回 usage 的输入 token | 838,823 | 4,455,517 |
| 已返回 usage 的输出 token | 17,282 | 128,550 |

本次没有终态模型调用失败，但网关共执行 43 次尝试，其中 **3 次达到 120 秒超时后重试，超时尝试累计约 6 分钟**。其中图片核验后的一次模型调用，先超时两次，第三次约 70 秒成功，总计约 5 分 11 秒。

从事件时间计算，模型阶段（含重试）累计约 **19 分 42 秒**；工具、自动审批、上下文组装等其余环节约 **3 分 37 秒**。因此，时间并非全花在搜索或 PDF 工具上。未返回 usage 的超时尝试可能未计入上表 token，不能把这些数字直接当完整计费量。

探索也明显增加：比对了多份版本、反复检查提取器和 PDF 对象。不能因为结果为 0，就把较慢过程解释为效率优化；本次没有为加速而中途改设置或打断它。

## 仍然存在的问题及处理

| 现象 | 原因/证据 | 本次处理 |
| --- | --- | --- |
| 最终声称使用“三种独立提取器” | pypdf 脚本和工作区 PDF 搜索都基于 pypdf；Exa 是另一路上游提取，但不能据此称三种算法独立 | 标记为证据独立性表述不严谨；不把答对数字等同于全过程所有表述正确 |
| 两次工具参数校验失败 | 向 `search_workspace_text` 传入不存在的 `max_results_scanned`，向 `exa_contents` 传入不存在的 `max_hints` | 工具返回明确校验错误，Agent 后续修正；保留失败现场，没有放宽 schema |
| 环境和脚本试错 | `importlib.util` 未显式导入、`pdftotext` 不存在、首版 PDF 对象遍历脚本退出码 1 | Agent 自行修正或更换方案；没有在本次实验中修改环境或生产工具 |
| 模型阶段超时重试 | 3 次单次请求达到 120 秒；至少两次仍持续收到推理流，但没有可交付工具调用/回答 | 保留网关逐尝试数值诊断；未在实验中更改超时，以免改变对照条件 |
| 镜像下载是零字节 | ReliefWeb 镜像结果的大小为 0、哈希为空内容哈希 | 保留原始结果，不将该空文件视为有效 PDF 来源 |

## 可复核记录

- [实际题目](D:/my-agent/workspace/experiments/gaia-ipcc-phrase-wording-20261016/review/question.txt)
- [完整最终回答](D:/my-agent/workspace/experiments/gaia-ipcc-phrase-wording-20261016/review/final-answer.txt)
- [工具调用及参数](D:/my-agent/workspace/experiments/gaia-ipcc-phrase-wording-20261016/review/tool-calls.json)
- [完整工具结果及错误](D:/my-agent/workspace/experiments/gaia-ipcc-phrase-wording-20261016/review/tool-results.json)
- [模型实际收到的工具结果](D:/my-agent/workspace/experiments/gaia-ipcc-phrase-wording-20261016/review/delivered-tool-results.json)
- [网关逐次尝试和 usage](D:/my-agent/workspace/experiments/gaia-ipcc-phrase-wording-20261016/review/model-attempts.json)
- [首轮指令/工具一致性及原始记录哈希核验](D:/my-agent/workspace/experiments/gaia-ipcc-phrase-wording-20261016/review/audit.json)
- [指标、失败点和来源汇总](D:/my-agent/workspace/experiments/gaia-ipcc-phrase-wording-20261016/review/summary.json)
- [原始事件数据库](D:/my-agent/workspace/experiments/gaia-ipcc-phrase-wording-20261016/run/cases/9f41b083-683e-4dcf-9185-ccfeaa88fa45/events.db)
- [原题的统计口径争议标记](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/adjudication.json)

以上是程序核验和 Agent 审阅记录，尚未经用户人工逐项复核。原题的数据库和结果文件哈希核验一致，原始判分没有被修改。可读导出不包含模型私有推理文本。本次没有修改生产实现、系统规则，也没有提交或推送代码。
