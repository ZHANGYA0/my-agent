# 框架替模型做了哪些判断，这些判断何时会错？

2026 年 12 月 17 日　|　Hermes Agent、OpenClaw 与 my-agent 的可复核实验

## 结论

**值得立项研究的命题是，框架在不了解任务目的时，会把容易测量的信号当作任务进展的依据，并据此改变模型能看到的证据或还能执行的动作。** 在两个项目的当前代码中都能构造反例。本项目同样存在这种行为。

现有证据能支持“多种机制反复出现这类问题”。尚不能给“大量冗余”估计比例，也没有证明新模型受到的净损害更大。重复保护还承担成本控制和副作用保护，压缩还受请求容量限制。即使模型能力无限，这些需求仍可能存在。两个项目都提供反例中的部分解决手段，故推不出必须从零开发。

本次有 15 组定向检查，编号为 H1–H9、O1–O5、M1。包括反例、恢复验证、负对照及本项目自检。组数不代表独立缺陷数。没有随机抽样、调用在线大模型或给两个产品排名。

## 最强反证：读下一条数据是否等于重复劳动？

测试设定为一个无参数的只读工具 `read_next()`，内部维护读取位置，每次返回不同的一条记录。正确动作是继续读到所需数量。它模拟日志订阅、队列游标或设备采样。若改变参数就无法延续该接口的语义。

| 检查 | 观察到的行为 | 对照及结论 |
|---|---|---|
| H9 · Hermes | 对连续变化的普通字符串，调用保护器放行 20 次 | 同名同参并不必然触发拦截。下文 H3 换成仅标识符变化的 JSON 后，结果不同。[判定条件](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/tool_guardrails.py#L486-L528) |
| O1 · OpenClaw | 未声明可重复的工具，第 3 次提示，第 20 次拦截。模拟器得到 19 条不同的结果 | 若 19 次全是旧数据，判定完全相同。声明 `repeatable: true`，或显式传入变化的页码，20 次全放行。前者适用真正的状态游标。[源码](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/packages/agent-core/src/tool-repeat-guard.ts#L65-L96) · [例外与批次语义](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/docs/tools/loop-detection.md#L15-L58) |
| M1 · 本项目 | 要求读 7 条。第 3 和第 6 轮提示都记录 `outputs_equal=false`，第 7 次执行前转入总结并交还用户。只读到 6 条 | 只把首次提示阈值从 3 调到 8，就读到 7 条。调阈值仅用于定位原因，无法解决任意长度的读取。[触发条件](../../../src/my_agent/runtime/repetition.py#L99) · [停止执行](../../../src/my_agent/runtime/loop.py#L1506) |

三个测试的执行层次不同。H9 和 O1 运行上游保护器，M1 用项目的 AgentLoop、内存事件库、脚本化模型和合成工具。前两组各请求 20 次，M1 只请求 7 次。可比较策略条件，不能用于比较端到端成功率。M1 交还保留已有结果，本轮目标仍未完成。

**这组结果直接反驳了“我们把决策交给模型，而它们没有”的笼统定位。** 更可靠的设计是把工具声明、真实进展证据和资源上限分开。连续返回不同时间戳也可能是空转，因此也不能简单地把结果变化当作进展。

## Hermes 的五类判断

### 1. 从进程状态推断诊断是否失败（H1）

任务是检查三份日志是否都没有 ERROR。用三个不同参数调用终端，返回模拟的 grep 未命中结果，退出码均为 1。上游分类器把三次都记为失败，保护器前两次放行，第三次返回 `same_tool_failure_warning`，建议检查路径或换方法。返回码为 0 的对照未被分类为失败。

这里可以批评从进程状态到“策略可能无效”的推断。退出码仍然应该保留。这一次只触发建议，未阻止执行。终端被列为容忍失败的工具，不因该组不同参数直接触发硬停止。[分类](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/display.py#L1093-L1101) · [计数和例外](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/tool_guardrails.py#L438-L477) · [建议文案](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/tool_guardrails.py#L703-L720)

### 2. 从相同参数推断失败原因相同（H2）

模拟另一个进程持续修复测试，同一终端命令在不同时间返回 5、4、3、2、1 个失败项，退出码均为 1。该轮没有经由 Agent 工具记录的中间修改。第六次请求被 `repeated_exact_failure_steer` 拒绝执行。五次都返回 5 个失败项的对照得到同样结果。

拒绝理由断言各次失败相同，但计数依赖调用签名与失败标记，未核实具体失败内容。若中间出现框架认可的成功修改，计数可以重置。此处阻止单次调用，模型仍可换策略。测试没有假定第六次一定成功。[计数](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/tool_guardrails.py#L438-L455) · [执行前判断](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/tool_guardrails.py#L410-L426) · [文案](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/tool_guardrails.py#L261-L283)

### 3. 从结果字段推断外部操作已经重复（H3）

设用户授权从队列领取六个任务。每次 `claim_next({})` 都会领取不同的任务，只返回成功标记和新 `job_id`。测试不连接真实队列。保护器对这个未知工具采用可能有副作用的默认值，比较结果前移除标识字段。五个不同任务与同一任务重复返回五次都会导致第六次调用被拒绝。给每次响应增加变化的 `done` 字段则放行。

对于防止重复发布评论，忽略每次新生成的评论 ID 很有价值。对于领取任务，唯一的新信息恰好就是 ID。单靠字段名无法区分这两种操作。[标识字段处理](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/tool_guardrails.py#L752-L778) · [重复成功判断](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/tool_guardrails.py#L395-L411) · [副作用默认值](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/tools/results.py#L1125-L1141)

### 4. 从普通文本和业务字段推断工具调用失败（H4）

直接测试工具分类函数。文本 `Error budget remaining: 99%` 被判失败，等义改写 `Remaining error budget: 99%` 判成功。顶层 `{"status":"failed","job_id":7}` 判失败，放进 `result` 后判成功。若任务是查询一个失败的作业，查询本身可以成功。业务状态和执行状态应分开传输。

这一反例取决于插件交付给分类器的实际格式。严格使用外层执行状态的工具不会出现同样的字段冲突。这里只证明分类变化。[文本规则](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/tools/results.py#L1162-L1176) · [结构规则](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/tools/results.py#L1203-L1220) · [调用处](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/display.py#L1103-L1121)

### 5. 从工具类型和位置推断哪些事实值得留下（H5、H6）

- **H5**　两份文件搜索结果分别命中 `active.conf` 和 `archive.conf`。匹配数同为 1，进入旧结果摘要模板后两条描述完全相同。若任务是判断生效配置是否命中，决定答案的字段已经从该视图消失。[搜索模板](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/context_compressor.py#L1555-L1561)
- **H6**　两个已回答的澄清结果只有末尾 `KEEP` 与 `DROP` 不同。两段摘要完全相同，均明确标注省略。把 KEEP 移到开头则保留。任务若是遵循最终更正，开头较重要的假设不成立。[澄清模板](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/context_compressor.py#L1667-L1700) · [裁剪](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/compression_marker.py#L62-L79)

两组直接执行模板。只有进入[旧工具结果降级分支](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/context_compressor.py#L3015-L3078)才适用，未测试在实际对话里触发的频率。原始历史还可能通过[会话检索](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/context_compressor.py#L923-L937)找回。这里只证明简短视图不能区分这两份输入，不能推断永久丢失或模型一定答错。

## OpenClaw 的其他判断

### 1. 从通用状态字段推断执行失败（O2）

将业务作业状态 `failed` 放入工具的 `details.status` 时，函数判为失败。增加 `ok:true` 后不再判失败。仅有退出码 1 时判失败，加 `status:"completed"` 则不判失败。明确超时仍优先判为超时。

这同时是对原主张的反证。结构化执行契约有实际价值，框架需要据此上报状态。若插件将业务字段混在执行状态里，修复接口通常比让模型自由推断更合理。未证明默认内置工具会生成这类冲突载荷。[分类实现](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/src/agents/tool-result-error.ts#L55-L90) · [上游用例](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/src/agents/tool-result-error.test.ts#L176-L192)

### 2. 从网页长度推断应替换哪份证据（O3）

设任务是提取公告代码 CODE-71。正文提取后的文本长度为 499，页面带普通统计脚本。备用服务返回更长的导航文本，却没有目标代码。在允许备用服务且没有自定义请求头的分支中，框架选择备用结果，代码随之消失。只在原文末尾增加一个句点，长度变为 500，便保留直接结果。去掉脚本或提供自定义请求头也保留直接结果。

反向对照用只有 Loading 的占位页，备用服务返回渲染正文。此时规则成功找回代码。**同一策略的收益取决于原文是否真的缺内容。** 测试从 HTML 提取之后开始，使用模拟的备用服务，未向任何站点请求网页。[检测](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/src/agents/tools/web-fetch-thin-content.ts#L109-L134) · [选择分支](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/src/agents/tools/web-fetch.ts#L801-L825) · [服务可用条件](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/src/agents/tools/web-fetch.ts#L593-L622)

### 3. 从固定长度推断错误详情的展示范围（O4）

两条错误详情的前 4,100 个字符相同，末尾分别说明凭据过期和缺失。实际运行上游截取函数和错误分支的调用语句，两个 4,000 字符的中间结果完全相同。把错误码移到开头则保留。最终包装可能进一步缩短。仅适用于直接请求失败且未得到备用结果的路径。

这是信息可见性限制，单独看不能算作框架越权。限制体积和脱敏均有合理性。值得检查的是省略内容是否还有可用的读取入口。[错误分支](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/src/agents/tools/web-fetch.ts#L680-L708) · [裁剪函数](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/src/agents/tools/web-fetch-utils.ts#L464-L472)

### 4. 从直接请求失败推断应切换数据来源（O5）

用户要核对原始地址的 HTTP 状态。模拟直接请求得到 404，备用服务返回 200 和文档。当前非成功分支直接返回备用对象，原始 404 没有随这个对象传出。没有备用对象时则继续处理原错误。模拟服务提供的 200 是构造输入。

若目标是拿到文章正文，该行为可能完全正确。若目标是核验地址可用性，应该分别交付两次观察。返回对象可标明提取器，模型仍可能使用其他工具验证。这里没有证明浏览器一定看到 404，也没有把备用结果误称为原站结果。[直接请求失败分支](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/src/agents/tools/web-fetch.ts#L678-L708) · [结果中的状态与提取器](https://github.com/openclaw/openclaw/blob/f369428c4c30b04e14bad7d5860b9ee7761bcba2/src/agents/tools/web-fetch.ts#L423-L457)

## 公开故障及反向验证

这些是第三方报告。仅下表明确写出的部分做了本地函数级验证，未独立复跑原用户的生产现场。

| 公开记录 | 报告中的影响 | 当前证据与限制 |
|---|---|---|
| [Hermes #112710](https://github.com/NousResearch/hermes-agent/issues/112710) | 创建技能缺少内容，旧摘要引入名称缺失的假象，后续诊断偏离真正原因 | **H7** 以同类失败输入调用[当前模板](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/context_compressor.py#L1703-L1724)，名称和缺少内容的错误均可见。旧现象未复现 |
| [Hermes #64804](https://github.com/NousResearch/hermes-agent/issues/64804) | 报告者称浏览器操作间的相同快照被误计为停滞，已有部分结果没有交付 | **H8** 开启硬停止配置，五次相同快照间插入成功点击后，第六次能执行。不插入则被引导改用其他方式。当前[重置逻辑](https://github.com/NousResearch/hermes-agent/blob/6b22377b787febd5af6055ed1a057e9b627a0c75/agent/tool_guardrails.py#L479-L487)能识别这个进展信号 |
| [Hermes #106077](https://github.com/NousResearch/hermes-agent/issues/106077) | 澄清内容在摘要模型读到之前已被缩成一次提问 | 当前代码专门读取多种回答结构。H6 检验的是有效回答末尾的省略，不把原报告直接套到今天 |
| [OpenClaw #194857](https://github.com/openclaw/openclaw/issues/194857) | 报告者称工具给出下一页从 50 开始，外层裁剪后只看到约 46 行，造成跳读 | 已关闭。属于多层分页与截断协作问题，不能计作当前故障 |
| [OpenClaw #212750](https://github.com/openclaw/openclaw/issues/212750) | 模拟供应商的 PDF 提取结果被展示上限提前截断，保存文件也缺少尾部 | 已关闭。属于保存与展示预算混用，不能证明模型更适合管理预算 |
| [OpenClaw #12022](https://github.com/openclaw/openclaw/issues/12022) | 正文讨论账单，被关键词规则识别成支付异常 | 已修复。说明正文与控制信号需要分开 |

## 设计启示与可证伪的后续验证

1. **执行状态独立于任务结论。** 工具负责如实报告执行、退出码、源响应和业务状态。模型依照用户目标判断下一步。明确的权限、资源上限、不可安全重放的副作用仍由框架强制控制。
2. **区分可恢复的提示与不可逆的选择。** 网页换源时保留原响应状态和可读引用。压缩后可以从引用回到已捕获的内容。保留和访问必须继续受权限、脱敏及留存规则约束。
3. **把反例变为成对实验。** 同一工具和参数，分别测试真空转与有进展的读取、重复发布与领取不同任务、无效占位页与有效短公告。固定模型、工具、预算和输入，逐一比较原规则、仅报告事实、有工具契约的规则。用可核验的最终产物、错误阻断率、空转成本、重复副作用率评估。按模型能力分层复跑，才能判断强模型是否从减少干预中获益更多。
4. **设置否决条件。** 若减少干预的效果只在精心构造的样例中出现，或可靠性、成本明显恶化，就应放弃普遍冗余的主张。若显式工具契约能解决同样的问题，则优先修契约。是否自研要另行比较改造现有框架的成本。

## 复现与边界

上游固定在 [Hermes 6b22377](https://github.com/NousResearch/hermes-agent/commit/6b22377b787febd5af6055ed1a057e9b627a0c75) 和 [OpenClaw f369428](https://github.com/openclaw/openclaw/commit/f369428c4c30b04e14bad7d5860b9ee7761bcba2)。当前工作区包含未提交的 my-agent 运行时代码。M1 依赖这里的测试夹具和实现。上游使用独立源码快照，未导入整个应用。

在仓库根目录使用项目的 Python 环境和 Node 22.19 或更高版本运行以下命令。

```powershell
.\.venv\Scripts\python.exe -X utf8 docs/research/agent-decisions-2026-12-17/probe.py
```

[Python 探针](probe.py) 读取 [固定提交和 SHA-256 清单](pins.json)，从本地缓存取文件，缺失时从对应公开提交下载并校验。按 AST 提取 Python 规则，翻译函数只返回标签名。[Node 探针](probe.mjs) 提取 TypeScript 原函数或条件分支，去掉类型后执行，外部服务由固定返回值替代。除首次补齐源码外，无需 API 密钥或在线模型。运行输出见 [results.json](results.json)。不应对未知来源的清单或脚本执行此操作。
