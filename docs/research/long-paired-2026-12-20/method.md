# 实验方法与复核

2026 年 12 月 20 日，Windows 本机。主测 8 道不同的公开题，四套 Agent 各做一次。两题单页对照与两题提高输出预算的补测都单列。没有挑选每题的最好成绩，也不把追加对照当成新的独立题目。

## 题目怎样选

选题先于主测。目标是在同一个模型上观察多轮工具调用、累积上下文和最终交卷。选择可离线作答、可确定性判分、材料有明确顺序或能分批读取的题。挑选依据包括题面、长度和任务种类，没有随机抽样。

| 编号 | 公开来源与内容 | 页数 | 原材料规模 |
|---|---|---:|---|
| G48 | GAIA 验证集，逐项核对招聘要求和申请人记录 | 11 | 招聘说明 1 份，申请人 50 人 |
| G37 | GAIA 验证集，食材别名配对后在另一份文件中找分类 | 12 | 工作表 11 行 × 9 列，另附 XML |
| L6 | LongBench v2，对局收益 | 11 | 166,770 字符 |
| L39 | LongBench v2，两篇草地渲染论文 | 8 | 118,549 字符 |
| L105 | LongBench v2，两部门的工作重点 | 11 | 159,675 字符 |
| L160 | LongBench v2，代码仓库理解 | 9 | 129,805 字符 |
| L211 | LongBench v2，汇总多轮对局金币 | 9 | 136,594 字符 |
| L252 | LongBench v2，根据手册判断最短路径算法的描述 | 11 | 169,982 字符 |

- [GAIA 2023 验证集](https://huggingface.co/datasets/gaia-benchmark/GAIA)使用与上一轮相同的本地数据。G48 的 PDF 用 pypdf 提取文字，xlsx 每 5 人一页并保留表头。G37 的 xls 每行一页，最后一页按顺序列出 XML 中的文本元素。原始行号从 0 起。评分同时使用[参考评分器](https://huggingface.co/spaces/gaia-benchmark/leaderboard/blob/main/scorer.py)和仓库实现，逐条断言一致。
- [LongBench v2 数据](https://huggingface.co/datasets/zai-org/LongBench-v2/tree/2b48e494f2c7a2f0af81aae178e05c7e1dde0fe9)使用 data.json 的行号。六题均标记 hard，前五题原长度分档是 short，L252 是 medium。全文按约 13,000 至 16,000 个字符分块，优先按换行、空格切分，合并后逐字符校验。原问题和四个选项不变。提示要求只返回一个大写字母，去掉首尾空白后与标签精确匹配。[原版评测](https://github.com/THUDM/LongBench/blob/main/pred.py)的提示与抽取方式不同。
- 主测要求从 start.txt 开始，每一页的末尾给出下一页文件名，文件名由内容哈希生成。问题、分页、页面次序和页内数据在四组间相同。按服务端收到的请求，记录工具结果中的页首、页尾标记。两端同时出现能证明两端进入了模型请求，不能证明中间没有缺字，或模型理解了全文。计分只看交卷结果，不以标记加分。
- 这种设计人为增加了读文件次数，也给出了顺序。能考察多轮读取和带着材料完成推理，不能直接代表自主规划、开放式检索、长时间修改代码或发生上下文压缩后的恢复能力。四选一有猜对的可能，公开题还可能存在训练数据污染。不能与原榜单分数横向比较。

## 同一模型和预算

沿用[上轮四组配置](../gaia-paired-2026-12-18/method.md)和[版本指纹](../gaia-paired-2026-12-18/versions.json)。运行时源码与该指纹逐文件核对。my-agent 使用包含工作区改动的本地版本与 system-v23，Hermes 使用 5b65d74，OpenClaw 使用 2026.12.14，Pi Coding Agent 使用 1.10.0。分别启用 read_text_file、read_file、read、read。各自用原生系统指令和工具定义，每题全新目录和进程，关闭外部搜索与持续记忆。my-agent 用 Responses，另外三套用 Chat Completions。

通过本机计量转发器直连 api.deepseek.com，指定 deepseek-flash 和 high。主测及单页对照单次最多 8,192 个输出 token，每题最多 20 次请求，进程超时 480 秒。计数包含返回给客户端的推理用量。输入包含缓存命中。并发负载、缓存状态、服务端采样和不同的冷启动开销影响结果，不根据耗时和总 token 推算生产费用。记录中单次输出恰好等于上限称为“用满”。没有记录模型的原始推理或所有终止帧，不能仅凭这个数判断模型当时在想什么。

首次执行时发生 7 条纯 HTTP 402 记录，没有任何模型响应或用量。充值后原样归档这些记录，只补跑没有得到服务的组合。运行失败、达到上限后未给答案均按未通过处理。若运行时返回了错误说明且 error 字段非空，即使它报告自身运行成功，也记作未交卷。

## 补充对照

1. C48、C37 保留原分页文本和重复表头，移去页间导航和标记、合并为一个文件，再加一对页首尾标记。原题和要求一致，提示页数改成 1。对照在看到第一批结果后追加，每组一次。
2. WG48、WL252 选取主测中 my-agent 和 Pi 有分差的两题，各重新运行一次。只把每次模型输出预算调整到 16,384。脚本核对与主测的题目、页面和提示哈希。未固定随机种子，追加运行的差异也可能来自采样。不能把两题补测并入主表。
3. [离线协议测试](probe.py)使用单独的本机模拟接口，工具真的读取 11 份合成文件。第 12 次返回空正文与单次输出上限信号。Responses 用 incomplete 和 max_output_tokens，Chat Completions 用 length。若有第 13 次请求，返回同一个固定字符串。逐轮检查可见页面和最终字符串。它只测框架是否继续请求和交付，不调用真实模型，不给真实题打分。也没有覆盖已产生部分正文、截断工具参数等分支。

## 复现

先按[上一轮运行说明](../gaia-paired-2026-12-18/runner/README.md)在新目录准备四套运行时、GAIA 题库和参考评分器。无需再跑短题。以下命令的 run.py 正式运行会使用 DeepSeek 额度。脚本默认跳过已有记录，只有完全未获服务的 402 才允许归档后重试。不要将含题目的原始工作目录发布到仓库。

```powershell
$env:PAIRED_RUN = 'paired-long-reproduction-01'
$dir = 'docs/research/long-paired-2026-12-20'
$python = '.\.venv\Scripts\python.exe'
$work = "workspace/$env:PAIRED_RUN/long-1220"
New-Item -ItemType Directory -Path $work -Force
uv pip install --target "$work/prep" xlrd==2.0.2
Invoke-WebRequest 'https://huggingface.co/datasets/zai-org/LongBench-v2/resolve/2b48e494f2c7a2f0af81aae178e05c7e1dde0fe9/data.json' -OutFile "$work/data.json"
& $python -X utf8 "$dir/run.py" gaia
& $python -X utf8 "$dir/run.py" long
& $python -X utf8 "$dir/run.py" control
& $python -X utf8 "$dir/run.py" wide my-agent pi
& $python -X utf8 "$dir/probe.py"
& $python -X utf8 "$dir/grade.py"
```

原现场各批次有重叠，包括按题号分批启动的 OpenClaw。可使用 PAIRED_CASES 指定逗号分隔的题号。评分程序在 40 条主测与单页记录齐备后生成结果，如果存在放宽预算的输入清单，还要求 4 条补测齐备。复现时请先在单独副本保留本次报告，评分输出默认写入本目录。
