# 浏览器错误原文反馈修复

日期：2026-10-14。目标：修复“浏览器动作失败，但模型不知道具体失败原因”的通用缺陷。
不写入 GAIA 答案，不修改评测分数，不以重复跑题代替工程验证。

## 1. 问题是什么

修复前，本地对照页面存在 `#name`，故意不存在 `#missing-diagnostic-target`：

- 点击 `#name` 成功，页面标题为 `Form`，证明浏览器可正常运行。
- 点击不存在的元素失败，但脚本只返回 `{"error_code":"BROWSER_ACTION_FAILED"}`。
- Python 层随后只报退出码，公共执行器再转换成“原因未知”的通用说明。
- 模型无法知道是哪一步、哪个选择器失败，也无法区分页面异常、浏览器故障和超时。

[修复前完整现场](D:/my-agent/workspace/public-benchmarks/gaia/20261014-browser-error-diagnosis-v2/result.json)。
该对照不访问外部网站、不调用模型。它证明信息丢失缺陷存在，**不反推旧 GAIA 现场的具体点击失败原因**；
旧现场已经丢失的信息不能凭后来测试补造。

## 2. 为什么出现

`browser_interact` 有三处连续丢失：

1. 页面 `Runtime.evaluate` 返回了异常详情，适配器却将其替换为通用错误。
2. Node 顶层捕获只保留错误代号和部分媒体状态，没有保留原异常。
3. Python 接收非零退出码后，再丢弃标准输出和标准错误。

排查还发现同类问题：网页渲染适配器忽略浏览器标准错误，CDP 错误只取 message，
页面异常被改写；浏览器内部错误页被判失败时，没有把该错误页内容交给模型。

## 3. 怎么处理

### 原文与工具解释分开

- 固定的 `guidance` 提供下一步建议，不拼接任意网页文字作为可信指令。
- `source_response` 保留已取得的完整诊断，明确标为 `untrusted_external`。
- 保留页面异常详情、原始描述、调用栈、CDP 原始错误对象及未知字段；
  保留浏览器进程的 stdout、stderr、退出码、超时和捕获状态。
- WebSocket 关闭、错误、事件处理失败也向等待中的调用传递原因，不只等到超时。
- 已知媒体错误仍保留原错误分类和经过校验的数值状态；未知错误不会因“不在白名单”而被删除。

### 补充准确的失败位置

动作执行前记录阶段、动作、选择器、从 1 开始的步骤编号，以及已完成步骤数。
进度也写入标准错误，因此进程被超时终止、没有最终 JSON 时仍能确定最后报告的位置。

例如本地对照实际得到：

```text
phase: step
step_index: 2，编号从 1 开始
action: click
selector: #missing-diagnostic-target
completed_steps: 1
原页面异常: Error: No element matched selector: #missing-diagnostic-target
```

“完成 1 步”不表示失败步骤一定没有副作用。操作可能已经发生、后续等待或验证才失败；
工具提示模型先检查状态，不盲目重试。另明确：新的 `browser_interact` 调用使用新的临时浏览器 Profile。
stderr 中可能还有无关后台日志，不能把任一日志行都当成已证实的主因。

### 只替换已知凭据，不按关键词删除诊断

根据本次解析的秘密引用值替换为 `[REDACTED]`，保留其他原文。
普通的 `Missing api_key` 不会被删除。兼顾 JSON/URL 常见转义；
在再次封装 JSON 前处理字符串，避免多层转义漏替换。

Node 启动或语法异常可能回显含配置的代码行；配置中含秘密时，也替换完整的配置 Base64 表示。
不承诺识别未知秘密或任意编码变体，不主动附带环境变量、请求头或其他秘密。

### 长错误服从统一上下文管理

本轮期间，另一项任务正在按用户要求迁移投递边界：**工具完整返回框架，只有上下文层负责限制模型输入**。
本轮没有覆盖或恢复其旧执行器逻辑。

因此当前验证要求是：完整脱敏错误保留在失败事件中；模型首屏超预算时，有明确的部分投递提示、
`result_ref` 和游标，通过 `tool_result_read` / `tool_result_search` 恢复，不重跑浏览器动作。
`source_response.truncated=false` 表示错误诊断本身完整；外层部分投递不意味着来源诊断被截断。
抓取内容本身超过硬上限，则仍是明确的来源读取错误，不冒充本地分页。

## 4. 验证与现场

### 真实浏览器 + 实际 Runtime 输入

使用本地 HTTP 页面、真实 Chromium/Node、生产 Runtime/Executor/ContextBuilder：

1. 先点击存在的元素，再点击不存在的元素，确认第 2 步失败、第 1 步完成。
2. 另测非法 CSS 选择器，确认原始 SyntaxError 说明保留。
3. 下一次模型输入确实包含原异常、失败位置和外部数据边界。
4. 脚本 Provider 读取这些诊断后，改用存在的选择器，真实浏览器执行成功。
5. 真实等待超时仍保留最后步骤；真实启动不存在的浏览器保留 `ENOENT`、路径等原始信息。

这里的 Provider 是确定性脚本，**证明传递链路和恢复操作可用，不证明真实 LLM 一定会主动选对恢复动作**。

最终现场：

- [不存在元素：失败事件、完整诊断、下一次模型输入和恢复结果](D:/my-agent/workspace/public-benchmarks/gaia/20261014-browser-error-latest-delivery-v1/missing-selector.json)
- [非法选择器：同样的完整链路](D:/my-agent/workspace/public-benchmarks/gaia/20261014-browser-error-latest-delivery-v1/invalid-selector.json)
- [最终相关测试报告](D:/my-agent/workspace/public-benchmarks/gaia/20261014-browser-error-fixed-final-v1/tests.xml)

### 长错误和凭据边界

构造约 39 万字符的浏览器错误，夹带已知测试凭据和末尾标记：

- 框架保留的正文与原文只差凭据占位符。
- 实际 Runtime 发出的模型输入按统一预算生成视图，逐段续读到末尾后与完整可读视图完全一致。
- 可以搜索末尾标记；浏览器底层操作只执行 1 次；后续读取仍标为外部不可信数据。
- 失败事件和模型可见内容不包含测试凭据。

测试代码见 [长错误全链路验证](D:/my-agent/tests/unit/test_browser_error_context_delivery.py)。
该测试使用明确的 262K 模型窗口隔离投递与续读链路，不据此宣称小窗口历史清理也已全面验证。

### 验证过程中发现的问题

- 初轮相关测试为 **68 通过、3 失败**：并行任务正在迁移投递层，旧测试仍断言执行器直接给分页首屏。
  不能把它称为已证实的生产缺陷或静默恢复旧架构；本轮新增测试改为验证新分层。
  原始失败报告保留在 `20261014-browser-error-fixed-v1/related.xml`，没有覆盖。
- 新测试编写时曾漏传 `AgentLoop.start` 必需的 `instructions`，以及误把 JSON 字符串当作已解码值比较；
  均属测试代码错误，修正后重跑，不作为 Agent 能力失败或通过。
- 另一任务仍在改上下文与公共测试，本轮只报告明确范围内的最终结果，不宣称整个仓库全量已通过。

## 5. 范围与结论

本轮覆盖 `browser_interact` 的浏览器执行、结果解析/验证，以及两种网页渲染后端的执行错误和内部错误页。
它修复的是错误信息传递，不是网站本身的故障，也不是对全部工具异常边界的全面验收。
未知错误原文保留，不将未经核实的原因写成结论；没有新增绕过审批或网站访问限制的能力。

### 验收结果

- 浏览器、HTTP 错误原文、媒体精确帧和 Runtime 错误投递相关回归：**88 通过、0 失败、0 跳过，160.02 秒**。
- 并行迁移更新后，再跑真实浏览器 → 模型输入 → 恢复、长错误续读和网页渲染：
  **18 通过、0 失败、0 跳过，70.43 秒**，
  [报告](D:/my-agent/workspace/public-benchmarks/gaia/20261014-browser-error-latest-delivery-v1/tests.xml)。
- 来源截断分支补充保留 stderr，相关 **6 项通过**，
  [报告](D:/my-agent/workspace/public-benchmarks/gaia/20261014-browser-error-latest-delivery-v1/source-limit.xml)。
- 最新 CDP 后端错误分类与原文保留 **6 项通过**，
  [报告](D:/my-agent/workspace/public-benchmarks/gaia/20261014-browser-error-latest-delivery-v1/backend-latest.xml)。
- 本轮涉及的浏览器生产文件及测试文件 Ruff 通过；生产文件 Pyright 为 **0 错误、0 警告**。
  默认仓库配置下 `git diff --check` 通过；Windows 行尾转换警告不是代码空白错误。

这些报告有重叠，不相加成独立用例总数。88 项回归期间另一任务还修改了网页渲染的来源截断分支，
因此补测最新分支，不把它冒充整个仓库固定快照的全量验收。
本轮四个错误采集核心文件在该回归前后指纹一致；网页渲染工具及上下文迁移文件的并行更新均保留。
[源码指纹与并行边界说明](D:/my-agent/workspace/public-benchmarks/gaia/20261014-browser-error-latest-delivery-v1/source-fingerprints.json)。

未提交、未推送；没有重新运行 GAIA 解题或产生新的解题模型调用。
