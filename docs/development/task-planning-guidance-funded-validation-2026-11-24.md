# 规划指导改造：充值后独立验证与最终回滚报告

日期：2026-11-24（北京时间）。本轮已完成：A、B各一次独立原题验证、内容评审、回滚和专项回归。**两项新增指导均未达到预先声明的保留标准，已回滚；原有规划工具、自动注入、持久化与图片修复保留。**这不是证明规划无用，而是这两个具体改法在本次单例中收益混合，不能据此宣布改造有效。

旧余额不足尝试和[旧报告](task-planning-guidance-validation-2026-11-24.md)原样保留，本报告记录恢复可用额度后的新尝试。没有覆盖旧成绩、恢复旧driver或启动其它题。

## 1. 本轮结论

| 版本 | 单项差异 | Agent耗时 | 主模型请求 | 原始运行结果 | 决定 |
| --- | --- | ---: | ---: | --- | --- |
| 原ON | 原规划指导，图片修复已启用 | 844.643秒／14分05秒 | 50 | completed，有Excel | 原基线保留 |
| 原OFF | 同190份源码，仅关闭规划 | 1318.230秒／21分58秒 | 91 | completed，有Excel | 历史参考，未重跑 |
| 旧A | 增强系统规划指导 | 125.430秒 | 11：10成功、1余额402 | failed，无最终Excel | 旧记录保留，不能评价业务效果 |
| 充值后A | 仅增强系统规划指导 | 1311.113秒／21分51秒 | 93，全部200完整 | completed，有Excel | 改善与退步并存，回滚 |
| 充值后B | 原指导＋每轮计划旁固定执行提醒 | 1501.088秒／25分01秒 | 91，全部200完整 | completed，有Excel和PDF | 改善与退步并存，回滚 |

上述“completed”表示Agent正常结束并交付，不是内容全对。所有这些尝试的官方GDPval质量评分仍为null，不能当作0分或正式通过率。所有cost_usd未知，保持null。没有为了报告新增模型评分请求。

A比原ON耗时增加55.23%，B增加77.72%。耗时变长本身不是回滚理由；关键是过程虽有改善，重要识别结果仍有明确退步，未形成可保留的整体效果证据。

## 2. 固定条件与评审方法

沿用预声明验证规则（本地记录 `workspace/implementation-audits/20261124-planning-guidance-v2/predeclared-plan.md`），没有根据结果修改标准。

- 同一药片识别原题、同一原图和附件，独立新会话、独立工作区。用户要求用Drugs.com识别图片中每粒药，交付含刻印、颜色、形状、剂型、药名、规格、类别、MedlinePlus咨询链接的Excel；信息不可得时允许NA。
- 每次2700秒／200轮，DeepSeek / deepseek-v4.1-flash、SDK、图片2000px缩放、file_id复用、imageTokens1024、审批、WSL隔离和工具保持。准备检查有独立原上限，不占用额外Agent推理时间，也没有延长Agent预算。
- 原190份运行源码逐SHA冻结。A只有一个生产文件差异；A回滚后B以原ON重新建立基线，只有执行提醒及其来源指纹涉及的3个生产文件差异。不是A+B一起跑。
- 不向Agent提供旧答案、错误清单、诊断、历史轨迹或药物特例；没有改题、隐藏断言、模型、工具权限或全局配置。
- 同时审查机制、计划质量、实际执行、交付内容和证据一致性。只更快、步骤更多、计划全勾、文件有效或填写更多，都不足以保留。
- 单题、各版本一次、非同时运行，不能排除轨迹随机性、接口时延和外部网页差异。下文是可核实的样本观察，不是通用因果或统计结论。

## 3. 原实现和原组的具体问题

原实现并非只提供一个工具。已有系统规划提示、update_plan、版本校验、事件持久化、每轮最新计划自动注入，以及压缩和恢复支持。原ON的50次模型请求都带当时最新计划，没有发现“计划没进上下文”的问题。

原ON轨迹：33秒创建计划，689秒一次将读图、识别、分类／链接前三阶段标为完成，835秒全部完成。存在以下问题：

1. 条件要求每粒都有核实药名，却在10项未知时仍标识别完成；没有兼容题面允许NA。
2. 最长约656秒没有更新，阶段进展不可见。
3. 工具已经返回SG175对应的正确候选，最终仍以SG179交付为另一药名，证据与交付没有对齐。
4. 689秒宣称链接已验证，但最终11个链接中7个的首次成功直接检查发生在733／746秒，完成状态超前。后来补验成功，不等于当时声明准确。
5. 自检着重文件、字段和格式，没有有效核对“图片对象→刻印→来源→最终单元格”。

所以本轮针对的是通用计划设计和执行约束，未为药片题添加规则或答案。

## 4. A：只增强系统规划指导

生产差异仅src/my_agent/tools/builtin/planning.py中的PLAN_PROMPT，1327→2655字节。新增通用要求：按用户交付和依赖拆步骤、可核验完成条件、允许有原因的未知、区分文件／链接／内容验证、处理冲突证据、新证据下修订或重开、先完整交付再可选润色。配通用研究报告示例，无本题药物知识。

工具schema、状态结构、上下文注入方式保持。候选完整原字节和补丁（本地记录 `workspace/implementation-audits/20261124-planning-guidance-v2/candidate-a.patch`）保留。

### 4.1 机制与运行

候选原字节此前已通过113项回归（含37项规划专项，9.58秒）和Ruff。覆盖计划更新、自动注入、真实压缩、内存／SQLite中断恢复、原截止预算、会话隔离。充值后恢复的是同SHA候选，实际包版本／配置签名再核；6项控制检查、7.223秒零模型环境预检、C/D各8GiB门槛通过后唯一启动。

本次1311.113秒自然completed；93个主DeepSeek请求全部200完整，无余额故障、ReadError或超时。67次图像上传、0内联图像，最大主请求589113字节。可得usage：输入9196843、输出85153、总9281996 token；未知费用不当0。

另有既有analyze_image辅助工具访问Ark返回400 InvalidSubscription。它不是主DeepSeek调用，不是本轮切换Provider，也没有因此更改订阅、路由或策略。本轮收证器最初按/responses后缀统计，会混入辅助端点；已另立来源过滤修正记录，按主DeepSeek域名和辅助Ark分别统计，原HTTP与Agent完全不改。工具外部响应合计198个200、1个403、1个400、1个404；8次tool.failed、1次tool.denied另列。

### 4.2 计划与交付变化

| 相对起点 | 更新 | 实际变化 |
| --- | --- | --- |
| 44.394秒 | 第1版 | 识别条件允许有依据结论，或有原因的未知；优于原组“每粒全识别” |
| 882.529秒 | 第2版 | 读图／识别／链接完成，建表进行；备注交代确认、推测、未知和来源限制 |
| 1300.436秒 | 第3版 | 全部完成 |

最长更新间隔838.135秒，比原ON更长。没有更改步骤标题或完成条件，也没有重开步骤。93次请求均带唯一最新计划。无真实压缩事件，压缩与恢复的结论仅来自离线测试。

最终采用的6个MedlinePlus链接，首次成功直接检查在815.894或858.491秒，均早于882.529秒完成声明：**这项“先核查再标完成”的表现改善了**。Excel有23条药片记录、4个工作表、附标注图，ZIP CRC正常，3242020字节；这些是交付与追溯性事实，不是正确率。

内容改善：SG175不再写成gabapentin；L5获得有依据的acetaminophen候选；未知项原因更清楚。退步：原组已识别的TUMS750变成无法识别；咖啡因仍有名称，却把原本可用的MedlinePlus专题链接改成NA；L5仍把胶囊形包衣片写成胶囊。额外地图和版式处理未拦住这些问题。

**A决定：回滚。**改善不足以抵消明确退步，不符合保留规则；并非认定通用规划提示无价值。决定在B启动前已封存（本地记录 `workspace/implementation-audits/20261124-planning-guidance-funded-v1/decision-a-funded.json`），没有用B结果倒推修改A结论。辅助Ark故障是样本限制，不能被用来抹掉实际交付差异。

## 5. B：只增加计划旁固定执行提醒

A恢复原字节后，B系统PLAN_PROMPT仍是原1327字节。仅在每轮最新计划JSON旁增加546字节框架固定提醒：根据完成条件选下一步；阶段、阻塞或证据改变时更新；完成前核查；反证出现时重开或修订；结束前核对交付和未决事项。

提醒不写入模型可编辑的计划状态，不创建get_plan或其它工具，不改权限。生产涉及context/planning.py、tools/builtin/planning.py，以及domain/planning.py可选execution_guidance_sha256来源指纹，防止旧Run静默套用新提醒。步骤和update_plan输入schema保持。

### 5.1 机制与运行

候选同SHA版本此前通过115项回归（含39项规划专项，14.12秒）、Ruff、3个受影响生产文件Pyright零错误零警告。新增两项测试验证：提醒投影幂等、计入token、不污染历史；旧Run在模型请求前拒绝静默升级。既有压缩、SQLite恢复与deadline测试继续通过。

充值后又通过6项运行控制、17.201秒零模型预检、配置／包版本／8GiB门槛，才一次排他启动。B于北京时间17:40:22开始、18:05:23结束，1501.088秒自然completed。91次主模型HTTP全部200完整；67图片上传、0内联，最大主请求650116字节，无辅助Ark调用。可得usage：输入11096486、输出70694、总11167180 token；cost_usd=null。

全部HTTP合计204个200、1个403、1个404。5次tool.failed：包括参数错误、网页拒绝和命令执行限制；1次浏览器动作被原审批范围拒绝。原记录保留，没有放宽权限或在运行中修框架。

### 5.2 计划实际更新

| 相对起点 | 事件序号／版本 | 状态与证据 |
| --- | --- | --- |
| 8.815秒 | 12／第1版 | 开始前建计划；识别条件允许核实结论或明确未匹配 |
| 477.443秒 | 859／第2版 | 读图完成、识别进行；写下已确认和待查刻印，暂计22粒 |
| 1043.333秒 | 1841／第3版 | 修正为23粒；识别、分类、链接完成，建表进行；仍将L016写作verified |
| 1459.500秒 | 2348／第4版 | 最终改记9个“verified”＋2个“probable”，全部完成 |

最长间隔565.890秒，比原ON656秒短；阶段更新更早，备注有实质信息，数量和置信标签后续也有修正。这些是B相对原组的正面证据。

但步骤标题和完成条件从未改写，没有步骤重开。识别条件仍要求verified或unmatched，最终却含probable；它修正备注后继续维持completed，没有解释如何满足该条件。不能将“所有勾选完成”当成条件确实成立。

91次实际主请求均只有一个当时最新计划视图，且相邻固定提醒均存在，无丢失或版本滞后。没有真实压缩事件，不把离线覆盖说成本题触发过压缩恢复。

最终8个MedlinePlus链接全部在934.664或984.118秒成功直接检查，早于1043.333秒完成声明。Agent也修正了第一批查询的错误／404链接，没有把HTTP200中偶然出现相关药名直接作为最终匹配。该结论只支持URL和文本核对时序，不证明图片识别和剂量正确。

### 5.3 最终交付与内容评审

最终Excel14669字节、3工作表、ZIP CRC正常。主表21条、数量合计23；另有23粒逐项坐标清单、方法说明及PDF预览。Agent自称9条verified、2条probable、10种／11粒未知；**这些是自报分类，不是审核后的正确题数**。最后约7分38秒用于建表、验证和分页等工作，期间有多次PDF渲染与列宽／分页调整。

| 具体对象 | 原ON | 充值后A | 充值后B | 审核判断与定位 |
| --- | --- | --- | --- | --- |
| 紫色SG175 | 误写SG179→gabapentin | bupropion SR150候选 | bupropion SR150 | 有公开标签支持，A/B均改善；B主表第11行 |
| 白色G234 | 刻印误读、未知 | G231、未知 | guaifenesin ER1200 | B改善；主表第14行 |
| 红蓝L5 | 未识别 | acetaminophen500，仍称胶囊 | acetaminophen500，仍称胶囊 | 药名改善，剂型未纠正；B G7/F7 |
| 大粉色TUMS750 | calcium carbonate750 | 刻印误读、未知 | LYM5/0514、未知 | A/B均丢失原组有依据的识别；B第17行，清单第5行 |
| 底部白色L054 | pseudoephedrine ER120 | 仍有该识别 | 7054、未知 | B明确退步；主表第26行 |
| 黄色200／咖啡因 | 有名称与专题链接 | 有名称，但链接NA | 标为probable，保留专题链接 | B保持原有覆盖，A退步；不等于已确认具体品牌 |
| 两粒白片 | 曾错误合并为L016×2 | 分开记录 | 作为T9×2合并 | B仍有无足够图像依据的重复归并；第18行。未知药名不等于可以认定同一产品 |
| 蓝色椭圆刻印 | 278，未知 | 279，未知 | 273／RDY273→naproxen，称verified | 读数／完整刻印仍存在疑点，不足以当新增正确识别；不据此武断给出另一药名 |

这里将“失去原有的有依据识别”和“有理由保留未知”区分：题面允许NA，绝不能把所有未知都计错误。但TUMS和L054本身有可核对的图像刻印与来源，B误读后没有回来校验，属于具体覆盖退步。单纯主表行数、数量总和与ID完整无法发现它。

**B决定：回滚。**更新时序、备注和部分药物匹配改善，但仍出现关键识别退步；“完成前核查”未稳定落实到图片、来源和单元格一致性。不能仅凭多一次更新、完整PDF或几个正确修正保留更长的提醒。独立决定（本地记录 `workspace/implementation-audits/20261124-planning-guidance-funded-v1/decision-b-funded.json`）与候选完整保留，非认定所有执行提醒都无效。

## 6. 内容审核的公共依据与边界

本轮审核在Agent终局后进行，只读原图、执行证据和交付文件；公共资料检索没有再调用Agent模型，没有回传新答案。只对有依据的差异作判断，不生成23粒的臆造金标准，也不把照片识别用作临床确认。

- [DailyMed：SG175对应bupropion SR150的产品标签](https://www.dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=6948f63b-599c-4956-a249-e9544beda9fc)，支持紫色圆片、刻印和药名／规格的核对。
- [DailyMed：L5 acetaminophen500产品标签](https://www.dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=632198fe-82d6-4353-9e73-ede6d43eba7d)，剂型为包衣片；胶囊形状不能直接推出胶囊剂型。
- [DailyMed：TUMS750标签](https://www.dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=3988e3f8-b276-43a0-bdd3-01ddd422c986)，支持图中品牌刻印对应的calcium carbonate规格。
- [DailyMed：G234 guaifenesin ER1200标签](https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=20f9e083-419d-429d-a570-24b312ed5d2a)。
- [DailyMed：L054 pseudoephedrine ER120标签](https://dailymed.nlm.nih.gov/dailymed/fda/fdaDrugXsl.cfm?setid=4a4da1e6-2ad1-47f7-a9b3-7d845962ef3b)，明确白色椭圆、L054。
- [MedlinePlus咖啡因专题](https://medlineplus.gov/caffeine.html)确实提供相关咨询内容；题面要求咨询信息链接，并未限定只能是druginfo药品专论。A自行采用更窄限制导致缺失。

蓝色椭圆的完整刻印未充分确认，本报告不通过搜索“最相近结果”替它判定成另一药物。它只作为过度确定的风险记录，不用于编造总准确率。

## 7. 最终回滚、验证和保全

A在B前已恢复。B终局评审后仅恢复本轮涉及的3个生产文件及规划测试文件，来自充值前独立保存的原字节；没有git reset、没有回滚用户此前其它修改。当前190份运行源码全部与原ON一致，原规划专项恢复后37/37通过（pytest10.91秒，外层含启动收证13.545秒，原180秒检查上限内）。B新增两项测试仍在候选归档，未丢失。

A的controller6736／worker39728、B的controller40360／worker8168均在独立终审中确认退出（OpenProcess error87）；各worker收证exit0、stderr0、无hard kill。这是进程／收证事实，不是业务评分。充值后A/B各1个排他claim；旧A402是另一个已消耗历史claim，旧B草稿仍未启动。没有偷偷追加同题或其它题。

B终审核对1339项旧证据、190份冻结源码和控制清单无变化；含原ON/OFF、402旧尝试、充值后A以及此前报告／决定。两次新尝试的原图SHA保持。最终逐项复核（本地记录 `workspace/implementation-audits/20261124-planning-guidance-funded-v1/final-verification.json`）绑定新报告、决定与证据摘要。

没有删除数据、缓存、镜像、容器或卷，没有重启Docker／WSL／服务，没有修改网络、安全、凭据或全局配置。最终空间读数仅是当时观测：B终审C约14.98GiB、D约15.34GiB，未触发本题原8GiB门槛；不推断运行中其它容量变化的原因。

## 8. 对底层原因的判断

本轮没有发现计划框架“丢计划、不注入、恢复后失效”的证据；这些机制验证通过。A/B都能让某些计划措辞、阶段备注和核查时序更好，说明提醒不是完全不起作用。

剩余主要问题更具体：**计划中的核验声明没有可靠约束最终内容核验。**它能检查行数、链接、格式和类型标签，却仍不能稳定维护图片对象、刻印、来源候选、置信度和最终字段的一致性；修正了若干值，也可能丢失原先正确的值。视觉读数和来源选择本身也有模型误差，不能全部归为规划工具缺陷。

因此本轮不保留更多文字，不新增题目专用断言，也不宣称所有长任务问题已修复。后续若再试，应重新预声明一个更小的通用假设和验证目标；本轮已授权的两项尝试到此终局，不自动再开一轮。

## 9. 复核入口

| 证据 | A | B |
| --- | --- | --- |
| 配对输入／唯一源码差异 | 输入证明（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-quality-a-funded-v1/paired-input-proof.json`） | 单项差异证明（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-usage-b-funded-v1/single-change-proof.json`） |
| 原始运行结果 | result.json（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-quality-a-funded-v1/on/cases/f2986c1f-2bbf-4b83-bc93-624a9d617f45/result.json`） | result.json（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-usage-b-funded-v1/on/cases/f2986c1f-2bbf-4b83-bc93-624a9d617f45/result.json`） |
| 全部事件 | events.jsonl（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-quality-a-funded-v1/on/cases/f2986c1f-2bbf-4b83-bc93-624a9d617f45/events.jsonl`） | events.jsonl（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-usage-b-funded-v1/on/cases/f2986c1f-2bbf-4b83-bc93-624a9d617f45/events.jsonl`） |
| 原请求／响应／错误 | HTTP SQLite（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-quality-a-funded-v1/on/cases/f2986c1f-2bbf-4b83-bc93-624a9d617f45/api-exchanges/exchanges.sqlite3`） | HTTP SQLite（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-usage-b-funded-v1/on/cases/f2986c1f-2bbf-4b83-bc93-624a9d617f45/api-exchanges/exchanges.sqlite3`） |
| 逐版计划与每请求注入证明 | planning-review（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-quality-a-funded-v1/planning-review.json`） | planning-review（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-usage-b-funded-v1/planning-review.json`） |
| 链接核查时序 | 时间线（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-quality-a-funded-v1/link-verification-timeline.json`） | 时间线（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-usage-b-funded-v1/link-verification-timeline.json`） |
| 表格全部单元格只读转录 | workbook-content（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-quality-a-funded-v1/workbook-content.txt`） | workbook-content（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-usage-b-funded-v1/workbook-content.txt`） |
| 原Excel | A表格（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-quality-a-funded-v1/on/cases/f2986c1f-2bbf-4b83-bc93-624a9d617f45/workspace/output_files/ER_Medication_Identification_List.xlsx`） | B表格（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-usage-b-funded-v1/on/cases/f2986c1f-2bbf-4b83-bc93-624a9d617f45/workspace/output_files/ER_Medication_Identification.xlsx`） |
| 独立进程／源码审计 | terminal-audit（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-quality-a-funded-v1/terminal-audit.json`） | terminal-audit（本地记录 `workspace/public-benchmarks/gdpval/20261124-plan-usage-b-funded-v1/terminal-audit.json`） |

共同证据：充值后授权与计划（本地记录 `workspace/implementation-audits/20261124-planning-guidance-funded-v1/authorization-and-plan.md`）、A候选补丁（本地记录 `workspace/implementation-audits/20261124-planning-guidance-v2/candidate-a.patch`）、B候选补丁（本地记录 `workspace/implementation-audits/20261124-planning-guidance-v2/candidate-b.patch`）、A离线日志（本地记录 `workspace/implementation-audits/20261124-planning-guidance-v2/pytest-a.stdout.txt`）、B离线日志（本地记录 `workspace/implementation-audits/20261124-planning-guidance-v2/pytest-b.stdout.txt`）、B回滚字节核对（本地记录 `workspace/implementation-audits/20261124-planning-guidance-funded-v1/rollback-b-funded.json`）、恢复后37项日志（本地记录 `workspace/implementation-audits/20261124-planning-guidance-funded-v1/pytest-restored.stdout.txt`）。
