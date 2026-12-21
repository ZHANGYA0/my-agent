# 规划指导A/B扩大样本验证报告

2026-11-24，Asia/Shanghai。用户要求多case或重复同case。本轮完成两道原题×原版/A/B，共 **6次新增独立尝试，全部自然completed**。这不是6题官方通过；官方质量评分均null。

**决定：A、B均继续保持回滚，不新增生产修改。** 有阶段性收益，但没有满足预声明的稳定净收益规则；不是证明规划能力或两段文字普遍无效。原有update_plan、最新计划自动注入、图片处理与文件引用修复均保留。

## 两项修改与隔离方式

| 版本 | 实际差异 | 想验证什么 |
| --- | --- | --- |
| BASE | 已有规划开启，原系统指导 | 新鲜同题基线，避免只跟旧单次最好结果比较 |
| A | 仅增强系统规划质量指导；一份生产文件，规划段1327→2655字节 | 更好拆解、完成证据、处理未知/冲突、核对交付后收口 |
| B | 保留原系统指导，只在最新计划旁加入固定546字节执行提醒及兼容指纹；三份生产文件 | 关键阶段/证据变化时更新，按最新计划推进，验证后完成 |

没有A+B叠加或题目专用规则，候选直接使用此前已通过验证的冻结原字节。本轮根工作树190份运行源码始终为原版，没有为派发切换生产源码。所有Agent只接收新鲜原题及原附件，不接收历史答案/本报告/诊断/隐藏评分。

同为DeepSeek、相同模型/SDK/工具/审批/WSL/图片尺寸与token配置、原2700秒/200轮。固定两路三波：med-base+sop-A；med-A+sop-B；med-B+sop-base。每份运行有独立排他claim、同配置指纹、6控制测试、零模型预检与C/D各8GiB空间门禁。没有自动替换失败或额外题目。交错减小顺序偏差，但不是完整随机试验，仍有接口/并发/轨迹混杂。

执行前方案与保留规则（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/predeclared-plan.md`）、源/控制冻结清单（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/orchestration-manifest.json`）、固定六次计划（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/experiment-plan.json`）。

## 全部新增结果

| 题目 | 版本 | Agent耗时 | 相对本次原版 | 主调用 | 计划更新 | 运行状态 |
| --- | --- | --- | --- | --- | --- | --- |
| 药片识别 | BASE | 13分53秒（832.708s） | +0.0% | 50 | 3 | completed |
| 药片识别 | A | 13分17秒（797.039s） | -4.3% | 60 | 3 | completed |
| 药片识别 | B | 18分01秒（1080.576s） | +29.8% | 73 | 4 | completed |
| SOP | BASE | 15分00秒（900.063s） | +0.0% | 88 | 4 | completed |
| SOP | A | 15分40秒（940.467s） | +4.5% | 77 | 7 | completed |
| SOP | B | 14分41秒（880.960s） | -2.1% | 111 | 5 | completed |

SOP BASE的900.063秒是45分钟预算内自然完成，不是900秒超时。每次原deadline未放宽，全部原结果保留，不挑最好混合。

药片同版本历史重复（这些不是本轮新增，也不替代新基线）：

| 版本 | 上次成功样本 | 本次成功样本 | 如何解释 |
| --- | --- | --- | --- |
| BASE | 14分05秒 | 13分53秒 | 时间接近，内容仍会波动 |
| A | 21分51秒 | 13分17秒 | “A稳定更慢”不成立，本次反而略快 |
| B | 25分01秒 | 18分01秒 | 两次药片均更慢，但SOP本次略快，不能泛化 |

旧OFF、旧A余额402和未启动B草稿单列保留，不混入成功样本质量统计。每版本药片只有2次、SOP只有1次，不能报告显著性、总体正确率或稳定因果。

## 内容及决策

| 修改 | 观察到的收益 | 关键限制或退步 | 决定 |
| --- | --- | --- | --- |
| A | 药片本次保留TUMS/G234/SG175/L054、推测备注；SOP需求清单和跨文档修正更明确 | Advil本次变未知，部分推测仍弱，剂型问题未消除；SOP fast-track图准入与正文冲突；视觉放弃还受框架调用路径问题影响 | 跨两类任务没有可确认净收益，继续回滚 |
| B | 药片图片地图、置信度、数量24→23；对模糊项目保守；SOP完整交付及渲染 | TUMS750错成高置信acetaminophen500，Advil/G234丢失；SOP把正式控制>$5,000阈值与Finance ifcost/ifbudget参与条件混用 | 有关键一致性负例，继续回滚 |

基线也存在错误。未知不自动错误，多填药名不自动更准；页数/更新数/自测78或81项不代表质量。完整题目英文、中文、实际过程、单元格/章节/页码、正反证与原交付链接见：

- 药片识别逐项对照（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/case-medication.md`）。
- Change Control SOP逐项对照（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/case-sop.md`）。
- 最终逐项裁定JSON（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/adjudication.json`）。

上一轮药片A/B都有更好与更差的项，本轮重复后应当修正过强概括：不是“总慢所以回滚”，也不是“发现某格错误就证明提示词造成”。保留规则要求跨任务的目标改善、实质收益、没有明确关键质量损失；目前达不到。所有样本和原决定保留，另写本报告，不回写旧结果。

## 机制、接口与工具层证据

459次主DeepSeek请求均HTTP200、完整EOF、capture_error空；有一次med-B的辅助analyze_image经既有Ark通道返回400 InvalidSubscription，不能把所有工具接口都写成功。HTTP耗时含服务/生成/传输，不是纯网络速度。可得usage总43,714,293 tokens，不一定等于最终账单，cost_usd=null非0；审阅没有新评分模型调用。

| 样本 | 主HTTP均次秒 | 首字节均次秒 | 主HTTP总窗口秒 |
| --- | --- | --- | --- |
| med-base | 5.718 | 0.527 | 285.922 |
| med-A | 5.655 | 0.642 | 339.308 |
| med-B | 4.589 | 0.411 | 334.995 |
| sop-base | 5.817 | 0.414 | 511.858 |
| sop-A | 7.555 | 0.253 | 581.712 |
| sop-B | 4.618 | 0.368 | 512.593 |

全部459次实际输入自动注入唯一最新计划，无revision滞后。BASE自己也改过完成条件，B药片改计数和条件；并非多写提示才会调整。没有真实压缩事件，也没有完成步骤重开；压缩/恢复能力只能引用前期离线验证，不能称这六次真实覆盖。

另外确认一个可复现的通用工具问题：WSL框架只对最外层Office命令提供Office资源/身份初始化，Python嵌套soffice没有相同路径。SOP A反复嵌套失败后把问题推广为全局不可用，停止视觉检查。事后单次零模型夹具11.758秒复现：直接--version成功，嵌套子进程134，8个原字节DOCX副本直接渲染8/8成功。外层Python0不等于soffice成功。这个证据支持改进工具能力边界提示/调用约束，不能全怪规划提示，也不能把事后渲染回填原Agent验证。本轮未实施该修复，没有改隔离、安全或Office配置。

## 验证、记录保全及边界

本轮6项调度回归、六份各6项控制检查，共42项通过；每份预检通过。A113/B115等前期源码回归与原版恢复37项已在完全相同字节上验证，本轮依据哈希复用结论，不冒称重跑这些测试。根目录原版190份源、冻结六份190源、控制、旧证据、原附件和交付在最终收证再次校验。

审阅器曾因合法空OOXML单元格/None转录报错，原错误保留；修正的是通用只读审阅器，原交付/Agent实现未动。8个DOCX副本共97页生成联系表，关键3页放大检查；不是逐字验收全部97页。两篇case页包含完整原文和中文译文，早期task-translations.md也保持原字节；终端默认编码导致的显示乱码已通过显式UTF-8只读确认，不是原文件损坏。

全部原始指标（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/study-metrics.json`）、自然终局（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/study-terminal.json`）、Office夹具记录（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/layout-review-result.json`）、版式审阅范围（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/layout-qa-observations.md`）、最终SHA与进程保全核对（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/final-verification.json`）。

旧报告不覆盖：[原单次验证报告](task-planning-guidance-funded-validation-2026-11-24.md)。本轮报告另一份同字节副本位于审计目录report.md。

后续若继续实现，应单独验证Office调用能力边界，以及源规则到图表/表单的语义一致性检查，逐项改、逐项复测；当前没有自动追加实现或新运行。新增六次授权已完成，两个候选都留档，生产保持原版。
