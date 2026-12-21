# GAIA 读表配对实测方法

2026 年 12 月 18 日，Windows 本机。把问题固定为“同一个 DeepSeek 模型面对相同的短表格，四套 Agent 各自能答对几题，付出多少模型调用和上下文成本”。

## 数据和判分

从已有 [GAIA 2023 validation](https://huggingface.co/datasets/gaia-benchmark/GAIA) 元数据中取 Level 1 或 2 且附件后缀为 .xlsx 的所有题。筛选过程只取题号、难度、问题和文件名。Level 1 有 3 题，Level 2 有 7 题。部分问题共用表格，10 道题对应 7 份不同的导出文本。题目和标准答案并非从未公开过，不能排除模型记忆或本项目既往调试的影响。

每份工作簿都用 openpyxl 读取，按表格原始顺序导出工作表名、坐标、单元格值和底色。RGB 底色取六位色值，主题色保留主题编号和色调。没有按题目抽取答案所需的行列，没有公式单元格。导出没有还原字体、边框等全部 Excel 格式。原始题面不改，只在前面统一添加文件位置、表格表示法、离线限制和只返回答案的提示。每个工作区只有一份 workbook.txt。完整性对照见[清单](manifest.json)。

成绩基于每题的首次正式运行。每个配置每题只有一个最终答案，进程失败或超时计未通过，同一运行内出现的多次请求全部计入。统一评分器处理首尾空格、数值、标点和列表，不人工抽答案、不用另一个模型判分。每组完成正式作答后才由评分器读入标准答案。使用 [GAIA 的 question_scorer](https://huggingface.co/spaces/gaia-benchmark/leaderboard/blob/main/scorer.py) 复核项目分数。该实验是修改了附件呈现方式和工具范围的公开基准小样本，不可直接与榜单对比。

## 四组实际配置

| 项目 | my-agent | Hermes | OpenClaw | Pi |
|---|---|---|---|---|
| 版本 | 本地工作区，基线 eb54c08，含未提交改动 | [5b65d74](https://github.com/NousResearch/hermes-agent/commit/5b65d74cc6a5ae49e7a063126c0c5c793f9a845b) | [npm 2026.12.14](https://www.npmjs.com/package/openclaw/v/2026.12.14) | [Pi Coding Agent 1.10.0](https://www.npmjs.com/package/@earendil-works/pi-coding-agent/v/1.10.0) |
| 入口 | AgentLoop + AgentService，内存事件存储，system-v23 | AIAgent.run_conversation，关闭记忆、背景复核和工作区提示文件 | agent exec 独立 CLI，禁用记忆插件和工具发现 | pi --print 独立 CLI，关闭会话保存、扩展、技能和项目上下文文件 |
| 工具 | read_text_file | read_file | read | read |
| DeepSeek 接口 | Responses | Chat Completions | Chat Completions | Chat Completions |

Pi 于同日按原输入清单补跑，沿用原三套的首批计分记录。它使用内置 DeepSeek 适配器和默认系统提示词，Node 24.16.0，CLI 只载入 read 工具。四套的工具功能范围一致，系统指令与封装格式不同。

所有请求经本机临时计量服务转发至 api.deepseek.com，模型为 deepseek-flash，推理强度 high。计量服务控制请求上限，去掉采样参数使服务端使用默认值，统计用量和返回的模型 ID，不改写试题和工具结果。单题限制 6 次请求、180 秒，每次最多输出 8,192 token。没有使用第二个模型、外部检索、命令执行工具或人工提示。原生工具的描述和结果格式由各框架决定。关闭了个人记忆与额外技能，仍保留各自的核心提示。工作区源码哈希与环境版本见[版本清单](versions.json)。

最先跑的 my-agent 版本直接调用 AgentLoop，未加载 InstructionAssembler。发现后在判分前补齐 system-v23，并单独跑完全部 10 题，主表统一使用带核心提示词的整批结果。初始结果单独保留为[精简对照](lean-control.json)。两次请求并未固定模型随机性，无法仅凭这两次结果估计提示词对准确率的净影响。开始正式题前还有独立的模拟读表题，用于排查 OpenClaw 工具开放范围和 Hermes 的 Windows Git Bash 路径。这些调试请求不计入任何正式用量。

## 数字能说明什么

- 输入 token 为 API 每次报告的输入之和，包括历史消息和已命中缓存的部分。按不同接口实际报告的口径统计。缓存命中受服务端状态、运行顺序和请求重复程度影响。输入减少多少不能直接换算成费用降低多少。
- 端到端时间从每题子进程启动算到退出，包括初始化、文件工具和清理。API 时间为本机转发器从开始外发到接收返回的累计时间，含网络。分组启动时间不同，多个进程存在并行负载。启动入口不同使冷启动耗时不适合外推到常驻会话。
- 每次请求记录的 prior_results 为发送上下文中上一阶段的工具结果数量。逐题 reads 使用这个数量的最大值，反映可见的结果数量，不是独立文件访问审计。
- 在查看正确率之前发现第 94 行对输出用量影响很大，因此额外列出剔除这一行的描述性统计。主表始终包含所有题。配对统计中，一方答对另一方未答对记为胜或负。同对、同错都算平。样本小且附件重复，配对精确检验仅供参考。
- 此次任务没有设计成触发网页自动切换、MCP 错误恢复或历史压缩。即使某一组表现更好，也不能据此把分差归因于这些设计。验证这些机制需要在同一框架内做单项开关对照，同时纳入规则会帮忙和会误导的两类样本。

[运行与复核说明](runner/README.md) · [评测入口](runner/bench.py) · [两套 Python 运行时](runner/worker.py) · [二次判分](runner/verify.py) · [统计脚本](runner/report.py)
