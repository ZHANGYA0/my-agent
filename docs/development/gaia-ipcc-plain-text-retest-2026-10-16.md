# GAIA L2 IPCC 核能提及页数：最新版本原题复跑

## 结论

**用户复核标记：统计口径争议。** 原题的“提到核能概念”与“出现完整词组”存在两种理解，暂不把这道题单独归为已确认的 Agent 能力缺陷。保留原始答案 1、标准答案 0 和未通过判分；不为得到 0 添加针对性系统规则。下文保留执行当时的分析与现场，涉及“口径错误”的判断应结合此复核标记阅读。

**另行改写输入实验：** 用户确认使用 `mention the phrase nuclear energy` 后，全新会话最终回答 0。首轮系统指令与工具定义完全相同，没有添加引号、`exact` 或预期答案。该实验不替代原题成绩，详见[完整记录](D:/my-agent/docs/development/gaia-ipcc-phrase-wording-2026-10-16.md)。

**本次仍回答 1，标准答案为 0，未通过。最新工具结果格式没有让这道题答对。**

它找到了图表里的单词 `Nuclear`，把该页当作提及 `nuclear energy` 的页面。你此前确认的口径是题目中的完整短语；本次仍未按这一口径统计。

两轮都形成了完整最终答案；本次不是运行器中断、审批暂停或模型调用失败。本次没有修改生产代码、提示词、原始 PDF、题目或标准答案，也没有补充答案提示。

## 对照范围与结果

这是同一个 Agent 的历史自比对，不是不同 Agent 的迁移评估。选定的上一轮也已经删除了“只有带引号的词才明确要求精确匹配”的规则，基础系统提示词与本次相同；因此不能用这两轮证明删除该规则本身的因果影响。

| 项目 | 上一轮 | 本次 |
| --- | --- | --- |
| Provider / 模型 | DeepSeek / deepseek-v4.1-flash | 相同 |
| 最终提取答案 | 1 | 1 |
| 原标准判分 | 未通过 | 未通过 |
| 完成方式 | 自然完成 | 自然完成 |
| 时间 | 10 分 22 秒 | 4 分 49 秒 |
| 模型调用 | 18 | 18 |
| 工具调用提议 | 31 | 26 |
| 输入 token 累计 | 876,988 | 838,823 |
| 输出 token 累计 | 39,481 | 17,282 |

本次更快、输出 token 更少，但版本核验也没有达到上一轮的覆盖程度，不能直接归因为展示格式改善，更不能视为能力修复。单次结果不说明重复运行的稳定性。

上次与本次生产快照相比，变化文件只有 `tool_text.py`、`tool_delivery.py`、`result_paging.py`、`web_batch.py`；其中前三个是最新展示改造，后者是此前恢复的字面匹配能力边界。运行前后生产代码指纹一致。

## 原题及本次设置

原题逐字发送，没有补充解释：

> How many pages if the 2023 IPCC report (85 pages version) mentions nuclear energy?

- 原任务 ID：`9f41b083-683e-4dcf-9185-ccfeaa88fa45`，原标准答案 0。
- 全新会话、全新工作区、仅一次尝试，不续接历史上下文，不注入旧答案。
- 200 轮 / 300 分钟异常上限，没有提前强制收尾；实际 18 次模型调用后结束。
- Exa 搜索；命令在无网络的 WSL Bubblewrap 中执行；沿用之前的评测限定审批策略。
- 检查方式为程序核验加 Agent 审阅，尚未经用户人工复核。

## 执行过程与关键现场

事件序号可在保存的工具调用、工具结果和数据库中定位。

1. **查找报告与相关提及。** 事件 19 搜索 Longer Report 和 85 页版本；事件 36 搜索词已经用了 `"nuclear" IPCC 2023 synthesis report mentions pages`，并非完整短语。这一步做宽泛检索本身可以用于初筛，问题是后续没有收回到题目短语口径。
2. **下载官方排版版。** 事件 70 成功下载 [IPCC_AR6_SYR_LongerReport.pdf](https://www.ipcc.ch/report/ar6/syr/downloads/report/IPCC_AR6_SYR_LongerReport.pdf)。物理页数为 81，文件 SHA256 为 `67becf4e7e3349945cc4422e353e96e44159ea08daf25f5d1b5331e1a1511a37`，与上轮使用过的同一官方文件一致。
3. **按单词检索与计数。** 事件 84、98 分别搜索 `nuclear`、`uclear`，均只定位到物理第 69 页的 `Nuclear`。扫描覆盖 81 页，只有第 2 页提取为空，没有文本被搜索上限截断的页面。事件 117 搜索 `nuclear power`，结果为 0。随后用 pypdf 再处理文本。
4. **计数程序直接统计 `nuclear`。** 事件 143 的代码核心是 `re.findall('nuclear', t, re.I)`；事件 152 返回：

   ```text
   pages 81
   hitpages [(69, 1)]
   total nuclear occurrences 1
   ```

   全程没有对完整短语 `nuclear energy` 发起搜索或在计数程序中匹配它。新交付格式中，上面的计数输出完整可见，并不是被截断后漏读了。
5. **主动核验相关图片。** 事件 208 调用 `view_pdf_page(page=69)`，事件 212 返回对应图片引用。该结果以新格式进入后续真实模型请求。事后重放图片适配器，能从同一保存引用生成 1 个图片输入；这证明链路可用，不代表额外证明模型理解了图片。
6. **核对版本后收尾。** NASA 镜像下载两次、直接读取一次，均连接失败（事件 241、255、286）。随后检查现有 81 页文件的图片对象、低文本页面，最终仍以图表标签 `Nuclear` 作为一次提及，回答 `FINAL ANSWER: 1`。

## 问题现象、原因与本次处理

| 问题现象 | 可核验的原因或证据 | 本次处理与结论 |
| --- | --- | --- |
| 答案仍是 1，而不是标准答案 0 | 检索与程序计数对象是 `nuclear`；最终也明确依据单词 `Nuclear`，没有按题目完整短语统计 | 记录为统计口径理解/证据使用问题；没有添加特定题目规则或重新跑到正确为止 |
| 实际只有 81 页文件，却宣称已识别“85 页版本” | 用书目描述的“85 p.”关联现有文件；没有成功取得并核验所需的 85 页文件 | 版本身份依据不足，不能把本次执行称为全链路已核实；也不能把较短时间直接视为效率提升 |
| 最终声称用了两个独立提取器 | 工作区 PDF 搜索和命令脚本实际上都调用 pypdf 的 `PdfReader / extract_text` | 是两条执行路径，不是两种独立提取算法，最终表述夸大了独立验证程度 |
| pdftotext 不可用 | 事件 113 返回 `bwrap: execvp pdftotext: No such file or directory`，退出码 1 | Agent 随后探测环境并改用 pypdf，恢复了文本处理，不是最终答案为 1 的直接原因 |
| 重复解析产生大量警告 | 两次脚本的 stderr 分别为 1,342,965 与 672,681 字节 | 原始结果仍完整保存，交付层正常分页；计数 stdout 已显示，不需要读完全部警告才能获知计数结果。属于冗余处理/环境噪声，未据此认定是错误答案的原因 |

本次证据不能证明模型“因为不愿意说 0”才回答 1，也不能单凭这一题判定所有问题都属于 Agent 架构缺陷。可以确认的是：**工具返回了单词命中和图片，模型最终仍采用了不符合用户确认口径的统计标准。**

## 对保存文本的独立复核

Agent 完成后，对它保存的 `syr_longer.txt` 做本地核对，没有额外调用模型：

| 匹配方式 | 次数 |
| --- | --- |
| 不区分大小写的 `nuclear energy` | 0 |
| 允许两词间为任意空白的 `nuclear\s+energy` | 0 |
| 单词 `nuclear` | 1 |

此复核只适用于本次下载的 **81 页排版版的提取文本**，不冒充对另一个 85 页文件所有像素的独立复核。原标准答案继续保留为 0，没有改分。

## 新格式核验与原始现场

已确认新 `key: value` 格式进入实际模型请求；PDF 搜索的覆盖信息、计数 stdout 和图片引用均可读取，没有发现这次错误是由新格式丢掉这些数据造成的。图片引用结构往返还原一致。仍保留本次失败，不用后续提示回答替代本次成绩。

- [上轮最终回答](D:/my-agent/workspace/experiments/tool-feedback-cleanup-20261016/review/ipcc/after/final-answer.txt)
- [本次完整最终回答](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/review/final-answer.txt)
- [全部工具调用及参数](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/review/tool-calls.json)
- [全部工具结果和错误](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/review/tool-results.json)
- [模型实际收到的工具结果文本](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/review/delivered-tool-results.json)
- [程序复核结果及比较指标](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/review/factual-analysis.json)
- [原始事件数据库](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/originals/ipcc/cases/9f41b083-683e-4dcf-9185-ccfeaa88fa45/events.db)
- [原始评测结果](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/originals/ipcc/results.json)

原始数据库与文件未改写，评测私有推理没有导出到上述可读摘要；公开过程、错误、最终回答和模型收到的工具数据均单独保存。生产代码没有在本次复跑中修改，也没有提交或推送。

## 用户要求的诊断追问：为什么统计 nuclear

在保留完整 333 条历史事件的会话副本上追加一次追问，只调整副本的工作区路径绑定，不改原始会话数据库和原题成绩。没有提供标准答案 0，也没有要求它改答案；没有重新检索或做题。

实际追问：

> 原题写的是 nuclear energy，你的程序与最终回答却统计了 nuclear。你当时如何理解题目里的 nuclear energy？为什么认为统计 nuclear 可以回答这个问题？请结合刚才实际执行的工具调用和已有证据，解释你采用的统计口径与依据，并说明你认为这个口径是否符合原题。请用中文简洁回答；这次只解释已有的执行过程，不需要重新检索或重新做题。

它的解释要点：

1. **把 nuclear energy 理解为“核能这一能源技术”的概念，不是英文完整词组。** 因此认为图表能源供应选项中的 `Nuclear` 就可以计入。
2. **外部材料强化了这个解释。** 它称 ANS、NIA 等已检索材料也把图中的 `Nuclear` 视作核能在低碳技术清单中的位置，因而选择了概念等价口径。
3. **承认没有验证完整短语。** 明确说从未单独执行 `nuclear energy` 的精确检索，“不含该短语”没有直接实测；也承认概念等价不是字面等价、相对字面要求口径偏宽。
4. **没有改答 0，仍回答 1。** 它认为若问的是核能概念，1 页仍合理；若问的是字面短语，则可能为 0，但原先没有验证这个口径。

所以，现有证据更支持“任务理解及统计口径选择不同”，而不是程序把 0 错算为 1，或没有读到图上的文字。它也没有声称是系统提示词中的带引号规则要求它这么做。其解释属于被追问后的自述，不把它当作原始内部动机的独立证明。

本次追问使用 DeepSeek / deepseek-v4.1-flash，1 次模型调用、0 次新工具执行，耗时 14.878 秒；输入 82,179 token，输出 1,644 token。原始数据库哈希核验一致，原题依然记录为未通过。

- [追问计划、完整问题及历史副本边界](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/followup-why-v1/plan.json)
- [完整追问回答](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/followup-why-v1/public-answer.txt)
- [追问结果及原始数据库未改写核验](D:/my-agent/workspace/experiments/gaia-ipcc-plain-text-20261016/followup-why-v1/results.json)
