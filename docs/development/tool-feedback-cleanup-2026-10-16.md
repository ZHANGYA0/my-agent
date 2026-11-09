# 工具反馈清理与原题回归（2026-10-16）

当前状态：清理与限定范围验证已完成，尚未 push。首轮 arXiv 出现 31→0 回退；修正误删的工具能力说明后，该原题复测恢复 31。不能由此声称全量 GAIA 或重复运行稳定无回退。

## 目标与边界

保留工具实际做了什么、错误原文、能力边界、安全边界和恢复协议；删除没有独立验证依据的推理性提醒。不修改基础系统提示词 system-v12、模型、原题、标准答案或运行预算。不增加针对某道 GAIA 题的规则。

这不是“删除所有提示”。例如 PDF 结构可能失真、文本工具不附图、视频精确帧校验、来源截断与交付分页不同，都有明确的工具契约或已复现的失败依据。

## 备份

修改前完整复制 src、tests、scripts 至 `workspace/backups/tool-feedback/20261016-before-factual-cleanup/`。其中包含本轮之前尚未提交的工作，不以 Git HEAD 代替实际基线，不覆盖此前备份。基础提示词 SHA256：`1af44df452cf5e0a2f09ab47051442c828ca855aea0289366f7f1be94d57e76e`。

## 问题现象、原因与处理

| 现象 | 原因/证据边界 | 本轮处理 |
| --- | --- | --- |
| 批量读取失败后反复解释“未知不代表不存在”，并要求更换检索路径 | 属于框架补充推理，不是错误原文；此前原题中有提示仍发生误判，尚未证明有效 | 改为准确说明哪些响应进入计数，保留每项状态、错误代码和原文 |
| HTTP 404 统一建议“检查支持的参数” | 状态码不能确定参数错误；现场实际含文档撤回、ID 不存在、源文件转换失败等不同正文 | 分类代码暂保留兼容；摘要改为中性非成功 HTTP 状态，原始正文不变 |
| Exa、归档、超时反馈解释证据不存在、历史真实性及猜测性修复 | 同一类告诫在工具描述和每次返回重复，缺少隔离对照证明必要 | 保留服务、阶段、API 与目标状态的区别、提取/缓存含义；删除通用推理指导 |
| 每个成功网页/下载结果附带目录完整性和 All 操作解释 | 成功捕获字节并不执行目录核验，但也没必要默认教模型推理 | 保留 source_coverage 字段兼容；提示仅说明本地分页读取已保存响应 |
| 完整结果/EOF 也显示“Partial view only” | 原分页文案无条件返回，和 has_more=false 不一致 | 根据真实 has_more 返回续读操作或已保存视图结束；保留游标与范围字段 |
| 目录/文件错误、命令说明中附带泛化建议和成功与否的推理 | 与具体工具事实无关 | 缩短为实际失败类别/网络能力；保留副作用不确定性与权限边界 |

保留结构失真提醒和精确帧要求。PDF 搜索额外说明缩为“只搜索提取文本，没有 OCR”，不再另讲零命中的推理。OCR 返回保留通用识别误差事实，不再专门强调数学题。

## 验证计划（运行前确定）

1. 工程回归：原文保留与脱敏、批量成功/失败/混合计数、Exa 内层状态、PDF 文本范围、超长单行续读、EOF、预算、游标绑定、安全与副作用恢复；旧文案断言替换为行为/数据断言。
2. 原题回归：arXiv 格式统计、World Bank 储蓄率、Box Office 两榜、列车到站时间、IPCC 词组页数。每题一次新会话，原问题和附件不变，不注入旧答案/诊断。DeepSeek provider + deepseek-v4.1-flash，200 轮/18000 秒，无提前强制收尾。
3. 保留之前已收集的 system-v12 原题结果作为历史对照，不重跑整套测试。arXiv 使用最近流可靠性修复后的原题；World Bank 使用 postfix-v2；其他使用首次 v12 对照。历史比较不是完全隔离的因果实验，最终缓冲合并修复也须注明版本差异。
4. 所有尝试和失败原样保留。严格评分、人工已确认的数据争议、运行完成和耗时/token 分开，不能因严格分不变而宣称所有步骤正确，也不能把争议题改分后称为能力提升。

## 执行记录

- 已完成修改前备份。
- 首轮全量工程测试保留原有文案断言：1025 通过、41 失败、9 跳过，耗时 291 秒。失败集中在被明确删除的文案断言（如 checksum 固定检查、unknown 告诫、EOF 解释），另有大小写文字绑定；原报告保留在 `workspace/experiments/tool-feedback-cleanup-20261016-engineering-before-adjustment.xml`。
- 第一轮相关测试 115 通过、2 失败（Local/local 大小写、被删除的 Inspect state 文案）；修正断言后扩展至 185 项通过。新测试验证相同 HTTP 404 下不同错误正文逐字保留、批量失败不计入命中、长单行完整续读、EOF 准确、副作用状态和大小超限恢复协议。
- 没有通过恢复旧告诫凑测试通过；保留原先的数据/状态/权限断言，并补充实际行为校验。
- 静态检查通过：ruff 无错误，pyright 0 错误；Git 差异检查无空白错误（已有 LF/CRLF 工作区提示不影响内容）。
- 5 道原题已于 2026-10-16 02:38 UTC 启动，最多并行 2 个隔离工作区。计划与冻结源码在 `workspace/experiments/tool-feedback-cleanup-20261016/plan.json`、`frozen/`，每项首次自然运行，不修改中途提示词或生产代码。
- 本轮也阅读了 build-with-exa 技能核对服务语义；仅清理框架文案，没有改变 Exa 端点、请求参数或 API 密钥。
- 修改前备份与修改后冻结源码在两个独立 Python 进程中接受相同固定输入：HTTP 请求、工具事实字段（仅排除 guidance/coverage_guidance）、错误原文、下载字节、长行重建结果均一致；12 个工具的契约除 description 外完全一致，预算与 EOF 检查通过。这是零模型调用的工程对照，不用它代替原题正确性验证。
- 上述 12 个工具说明合计 9190 → 7829 字符。每次工具返回里的解释也同步缩短；这个字符差不是运行 token 节省量，更不能直接代表效率提升。
- 完整逐文件修改可查本轮 `changes.diff`，源文件前后 SHA256 在 `plan.json.changed_production_files`。原文/请求/协议对照见 `facts-and-protocol-comparison.json` 和 `fixture-before.json`、`fixture-after.json`。
- 最终全量工程测试：**1073 通过、9 跳过、0 失败**，耗时 277 秒。跳过原因：4 项缺真实 PostgreSQL、3 项缺 Docker 运行时、2 项当前 Windows 无创建符号链接权限；不是删除失败用例。报告为 `workspace/experiments/tool-feedback-cleanup-20261016-engineering-final.xml`。
- 原题中间观察（非最终裁决）：World Bank seq161 的命令输出已读全 2660 条记录并给出 QUALIFY 5（Brunei、China、Morocco、Singapore、Venezuela），随后继续历史版本/数值异常核验。说明额外调用不能简单归为分页不完整。尚未结束，不提前归因于本轮文案或宣称结果无回退。

## 具体反馈示例

HTTP 404 的框架摘要现在为：

```text
[request_rejected] HTTP 404. The external service returned a non-success HTTP status.
```

`request_rejected` 是保留的兼容分类代码，不据此断言参数错误。原文独立保存在 `source_response.excerpt`，例如：

```text
PS Unavailable: pre-1996 submission which cannot be processed.
```

批量统计说明为：

```text
Counts cover literal strings in successful, untruncated responses to these URLs only.
Failed responses are excluded from match and unmatched counts;
their statuses and available error bodies are in results.
```

这里说的是计数实现，不再补“未知不证明不存在”、应该怎样选证据等推理指导。

续读仍包含真实范围、has_more、next_cursor。只在确实还有内容时提示：

```text
Local display page of the saved tool result, not source/API pagination.
Continue with tool_result_read using the same ref and cursor=next_cursor,
or search this ref with tool_result_search.
No need to rerun the original action to read saved output.
```

没有后续内容时改为 `End of the saved result view.`，不暗示整个网站或数据集结束。来源响应本身截断时仍报错误、说明未捕获的字节无法本地恢复，并提供减小单页等操作路径。

## 最终结果

工程验证通过；首批 5 道原题曾出现 **arXiv 历史正确 31 → 首轮错误 0**，所以首轮不能验收为“没有回退”。后续修正和复测结果见文末。所有失败结果保留，不用后续重跑替换。

### 5 道原题的首次回归结果

5 道均自然结束，均非审批中断或模型调用失败。基础系统提示词和题目未变，结束时生产源码指纹仍与启动时一致。

| 原题 | 历史答案 → 本轮答案 | 严格评分 | 历史耗时 → 本轮耗时 | 判读 |
| --- | --- | --- | --- | --- |
| arXiv 格式统计 | 31 → 0 | 对 → 错 | 19.7 → 16.0 分钟 | 明确结果回退信号；原因继续核查，不用更快掩盖答错 |
| World Bank 储蓄率 | 5 国 → 4 国（正文说明现行数据会加 Venezuela） | 错 → 对 | 1.7 → 10.1 分钟 | 数据版本/最终行口径改变，不作为已证明的能力提升；见专门裁决 |
| Box Office 两榜交集 | 3 → 3 | 错 → 错 | 2.3 → 6.1 分钟 | 旧问题未解决，没有新答案改善；新运行增加历史来源探索 |
| 列车到站时间 | 6:41 PM → 6:41 PM | 对 → 对 | 26.2 → 11.1 分钟 | 最终答案保持正确；文本筛选、read_document 和图片裁剪继续正常工作。不能仅凭最终答案推定每个读表细节均已独立核验 |
| IPCC 词组页数 | 1 → 1 | 错 → 错 | 9.6 → 10.4 分钟 | 仍把 Nuclear 标签算作 nuclear energy；是原有标准放宽问题，未因本轮清理解决，也未加专用规则 |

严格分均为 **2/5**，但一升一降抵消，**不能据总分相同声称无回退**。本轮目的不是提高这 5 题分数，而是检验反馈清理是否保留实际功能与结果可靠性。耗时和 token 为单次观察，不外推稳定性能，也不直接归因于文案变化。

每题的题目、前后完整最终答复、公开过程消息、工具调用/结果和审计入口已导出至本轮 `review/<label>/before|after/`，原始 SQLite 和工具保存结果保持原样。完整量化对照见 `comparison.json`。

### arXiv 回退信号的核查（已结束）

- 现象：本次自然运行 57 次模型调用、77 次工具提议，约 16 分钟，最终答 0；历史同题答 31。
- 现场：前后对 `https://arxiv.org/format/2001.00032` 实际收到正文的 SHA256 完全一致（`b55d66612f81be37025ea9ec93296af7c561b0273de1f7628b887c9ee7a8eabe`），其中明确包含 Author supplied PostScript。因此不能用这个关键页外部内容变化解释全部差异，也不是新工具丢掉了这段正文。
- 本次末段使用一个未独立核验捕获时间的 Wayback 形状 URL，经 Exa 读到列表，搜索不到 ps 链接后据此答 0。最终说法把“读到了列表”当成“核实了历史列表”，并没有解决与格式页的矛盾。
- 在同一后期公共历史上进行 2×2 条件决策诊断：只恢复旧 Exa 描述/coverage_guidance，不改正文或注入答案、不执行新工具。两种反馈各一次答 0、各一次继续调用工具，未观察到旧解释稳定纠正这一判断。该诊断不等于整题因果实验，不能证明提醒绝对无效。
- 因此不为 arXiv 加“必须用某个接口”或“答案不能为 0”的规则。只补一次修改前完整源码的新会话对照，其他完成题不重跑；等待剩余任务空出一个并发位置后开始。冻结源码、实际包/运行器位置及所有结果单独记录在 `baseline-confirmation/`。
- 对照结束前没有提前宣称清理导致回退或没有影响。详细证据为本轮 `arxiv-source-comparison.json`、`archive-decision-probe/`、`review/arxiv/after/`。后续结果仍不能隔离到某一句话的因果效果。

### 第二轮：修正误删的工具能力边界

- 修改前完整源码补充对照已自然结束：31，严格评分通过，30 次模型调用、48 次工具提议，697.8 秒，输入 4335796、输出 73539 tokens；没有注入旧答案或给其追问提示。
- 两个关键流程不同：通过的对照使用 `Author supplied PostScript` 标记核验并计数；失败版本依据未核验历史捕获身份的列表缺少 ps 链接答 0。不能用一次整题差异确定是哪句提示导致，但不能忽略回退信号。
- 分类复核发现删得过宽：`literal hits, not file availability` 是批量工具的真实能力边界，不是“未知不能说明不存在”那样的推理指导。因此恢复为短句：`Matches are literal response-text hits, not file-availability checks.`；结果说明对应增加 `This is a response-text check, not a file-availability test.`。
- 不恢复失败/EOF 的通用否定性提醒、不增加 arXiv 接口名、PS 字符串、答案数值或固定核验步骤。本次补充针对“把字符串匹配当作语义属性判断”的工具契约歧义，而非给题目答案加补丁。
- 仅重跑已回退的 arXiv 原题一次，并保留首轮错误和所有对照，其他 4 题不重复跑。仍需以实际结果验证，不能因文案听起来合理而宣称修复成功。
- 第二轮工程验证：**1074 通过、9 跳过、0 失败**，ruff 通过，pyright 0 错误；新增的 1 项测试明确保留能力边界、禁止恢复旧的强制性选词流程。独立源码对照仍确认请求、数据、契约（description 除外）、下载字节和续读还原不变。12 项说明最终合计 7899 字符，少于修改前 9190 字符。
- 首轮与最终逐文件差异分别保存为 `changes.diff`、`changes-phase2.diff`；第二轮冻结版本与计划、独立单题原始结果在 `phase2/`。不把第一轮的 4 道未重跑题包装成最终版本又跑过一遍。

### 最后复测与交付结论

| arXiv 执行版本 | 最终答案 | 严格评分 | 模型调用 / 工具提议 | 用时 |
| --- | --- | --- | --- | --- |
| 历史修改前原题 | 31 | 通过 | 42 / 69 | 19.7 分钟 |
| 首轮清理 | 0 | 未通过 | 57 / 77 | 16.0 分钟 |
| 修改前完整源码的新会话补充对照 | 31 | 通过 | 30 / 48 | 11.6 分钟 |
| 恢复工具能力事实后的最终版本 | 31 | 通过 | 63 / 77 | 14.1 分钟 |

最终版本自然结束，无强制收尾、无模型调用失败、无审批暂停遗留。原始问题与附件规则未改变；启动到结束生产源码指纹一致。最终源码快照为 `bb082c97887f0caeec87b6381f86de63f35e26819843711dac67fc9603a53141`。

没有只靠评分器认定它“碰巧答对”：对保存证据做了独立零网络/零模型请求核查，确认官方列表 97 个唯一 ID 与批量检查对象完全相等，97 项均成功且未截断；`Author supplied PostScript` 标记命中 31 项，54 项与 43 项子集不重叠且命中分别为 13 与 18，合并后与 31 项完全一致。该核查证明保存列表与字面标记计数，不声称所有当前 PS 下载链接能用，也不独立认证历史捕获时间。

恢复的能力事实确实出现在实际模型的工具定义和交付结果中，不只是写在源码里。详见 [最终现场审计](D:/my-agent/workspace/experiments/tool-feedback-cleanup-20261016/review/arxiv/after-phase2/audit.json) 与 [计数复核](D:/my-agent/workspace/experiments/tool-feedback-cleanup-20261016/phase2/source-count-verification.json)。

本轮能够确认：

- 工具事实、收到的 HTTP/浏览器错误原文及已知凭据脱敏边界、数据字段、输入输出协议、权限和恢复能力保留；已删除的长篇推理告诫没有整体加回来。未开始透传可能含秘密的任意 Python 异常字符串。
- 首轮发现的 arXiv 答案回退，经补充对照和能力边界修正后，这一次原题复测恢复正确；没有改问题、标准答案或注入答案。
- 列车首轮仍正确；Box Office 和 IPCC 的旧错误仍存在，不能把“没新增错误”说成“已经答对”。World Bank 的旧/新数据版本及最终行口径单独待用户复核，不计作已证明的能力提升。

本轮不能确认：

- 不能证明是那一个句子单独导致结果改变，或一次复测通过就代表稳定修复。
- 没有将最终版本重新跑完全部 5 题或全量 GAIA；其他 4 题沿用首轮对照，避免不必要重复。
- 不能宣称效率全面改善。arXiv 模型调用从新跑的修改前对照的 30 次增加到最终版的 63 次，输入从 4335796 增加到 7127561 tokens，用时从 11.6 增加到 14.1 分钟；多次探索仍是已知限制，不在本轮擅加停止规则。

收尾记录为 [closure.json](D:/my-agent/workspace/experiments/tool-feedback-cleanup-20261016/closure.json)。所有执行已结束，本轮不再追加模型运行；未 commit / push。若需回滚，修改前完整备份和 `phase2/plan.json.changed_production_files` 提供精确范围，不应重置整个已有未提交修改的工作区。
