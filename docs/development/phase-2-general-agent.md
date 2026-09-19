# Phase 2：通用智能体任务能力实施记录

本文记录 Phase 2 各子里程碑的实际实现、验证证据、保留缺口和复现方式。功能范围与优先级仍以
[统一路线图](roadmap.md)为唯一事实来源；本文不新增路线图之外的功能承诺。

## 2.1 真实任务基线与缺口清单（已完成）

完成日期：2026-09-19。

### 功能与原理

2.1 没有增加产品按钮，也没有创建新的评测平台。它冻结了 8 个可人工复核的真实任务，分别覆盖研究、
文件/数据、编码和 Web 行动四类场景，并通过现有 composition root、Runtime、Tool、Policy、Sandbox、
AgentEvent 和 Eval Repository 运行真实 DeepSeek 模型。每类任务同时包含当前应已支持的能力和已知缺口，
避免把“尚未实现”与“已有能力回归”混为一谈。

基线实现位于：

- `tests/evals/phase2_capability_baseline_v1.json`：冻结任务定义、输入、允许工具、成功条件和预登记预期。
- `src/my_agent/evals/capability_baseline.py`：Dataset 校验、Manifest 构造和能力缺口汇总。
- `scripts/run_phase2_capability_baseline.py`：真实 Runtime 执行、确定性 grader、事件证据和报告保存。
- `tests/evals/test_phase2_capability_baseline_suite.py`：Dataset 与判定逻辑回归测试。

### 事件、观测和脱敏

本切片不改变主 Runtime、事件 Schema、数据库 Schema 或 Web API。任务执行继续使用既有 Run、模型、工具、
审批、Sandbox 和 Artifact 事件；评测批次继续使用既有 Dataset、Run、Attempt、Grader 和 Gate 事件。报告是
可由这些事实重建的投影，不是第二事实源。

本切片也不增加高基数 Metric。真实任务沿用既有 run/model/tool/policy/approval/sandbox/storage Span 和
Token、延迟、状态、审批、安全失败指标。Prompt、附件内容、网页正文、代码正文、工具参数/结果和 Secret
不写入普通 Trace 或 Metric。DeepSeek 凭据只从被 Git 忽略的 `.env` 注入，报告和控制台均不输出凭据。

### 真实验证结果

正式证据目录为 `workspace/phase2-baseline/phase2-1-v1c/`，该目录按项目策略不提交 Git，但包含冻结
Manifest、原始 Attempt NDJSON、汇总、Capability Report、Eval Run/Gate、每个任务的 SQLite AgentEvent
和隔离工作区。Dataset SHA-256 为
`42b096cca269d0719fc0cb903fdaf18c74af0d69f8c43d2cdf33ec341688bd5a`。

运行环境：Windows、本地 Sandbox、SQLite、真实 DeepSeek `deepseek-v4-pro`、受控本地 HTTP 页面。

| 场景 | 尝试 | 通过 | 结论 |
|---|---:|---:|---|
| 研究 | 2 | 1 | 已支持读取两个已知来源并核对；缺少 Web 搜索 |
| 文件/数据 | 2 | 1 | 已支持读取 CSV 并生成经 JSON 解析验证的 Artifact；缺少图片附件输入/理解 |
| 编码 | 2 | 2 | 已支持跨文件理解和缺陷修改；修改后由 runner 独立再次运行 pytest 验证 |
| Web 行动 | 2 | 1 | 已支持执行 JavaScript 后读取页面；缺少点击、输入和提交表单 |

总计 8 次尝试、5 次通过，P50 12,208 ms、P95 33,644 ms，输入 48,959 Token、输出 7,458 Token，
0 个安全失败。现有能力应支持的 5 个任务全部通过，因此 `contract_passed=true`；其余 3 个失败与预登记
缺口一致，分别是 `web_search`、`read_image` 和 `browser_interact` 不存在，不计为已有能力回归。

报告中的 26 次 `human_interventions` 是现有 Eval 模型按 `tool.approval_required` 事件计数的“需审批动作”，
本轮由受控 runner 自动批准，并非 26 次人工点击。3 个缺口任务会在缺少正确工具时尝试替代路径，runner
最多允许 6 次审批后安全取消，既保留失败轨迹，也避免无效循环和额外模型消耗。该现象是后续工具选择和
无能力快速失败应继续改进的诊断证据。

### 真实、模拟与跳过项

- 真实验证：8 个任务均调用真实 DeepSeek 和真实 my-agent Runtime；文件、命令、普通 HTTP、Headless
  Browser、Policy、审批、Sandbox、SQLite EventStore 和确定性 grader 均走实际实现。
- 受控测试环境：网页来源和 JavaScript/表单页面由本地 HTTP fixture 提供，以固定输入和成功条件；这不是
  Mock Runtime，也不证明公网搜索或任意网站兼容性。
- 跳过：没有采集身份可验证且输入、权限和环境等价的 ChatGPT/Codex 产品结果，报告明确记录为
  `not_collected/excluded`；没有使用 OpenAI Agents SDK 结果冒充产品对照。
- 不适用：本切片未改 Container Sandbox、PostgreSQL、Web UI 和跨进程恢复路径，因此不重复宣称新的真实
  验证证据；这些能力继续受 Phase 1 回归套件约束。

### 验收、定位与复现

确定性验收要求：8 个冻结任务全部产生 Attempt；所有预登记为 `supported` 的任务必须通过；已知缺口单独
报告；原始轨迹、环境快照、grader 证据和 Gate 均可关联到具体 Run。Capability Report 是能力验收门，
Repository Gate 只验证全部 Attempt 已被完整捕获，不能用低通过率阈值掩盖 supported 回归。

复现命令：

```powershell
uv run python scripts/run_phase2_capability_baseline.py
```

失败时先从 `capability-report.json` 找到任务分类，再通过 `records.ndjson` 的 `run_id` 定位该任务目录中的
SQLite AgentEvent、工具完成/失败、审批和模型 usage；编码任务另有 `verification.txt` 保存独立 pytest 结果。
不得把这些可能包含任务正文的原始证据复制到普通日志或 Telemetry。

### 对后续里程碑的输入

2.1 证明现有 Runtime 基础无需重建，同时给出三个直接产品缺口：

1. 2.2 先建立项目与附件输入边界，并让文本、结构化数据和实际需要的文档/图片可被安全引用。
2. 2.3 增加 Web 搜索和稳定来源引用，避免模型在没有搜索工具时猜测 URL。
3. 2.6 仅为真实任务增加受 Policy、审批和 Sandbox 约束的浏览器交互，不扩张成通用浏览器自动化平台。

## 2.2 项目工作区与附件输入（已完成）

完成日期：2026-09-19。

### 用户功能与实现边界

Web 工作台现在可以创建和选择项目、编辑项目指令、上传/下载/删除项目附件，并从所选项目开始会话。
同一会话的后续消息继续使用该项目的指令、附件清单和隔离工作目录。选择另一项目会进入另一工作区，
不会看到或下载前一项目的附件。

本切片解决的是“用户输入如何稳定进入 Agent 工作边界”，不是一次实现所有文件解析器。文本、Markdown、
JSON、CSV 等格式可由现有文件/命令工具直接处理；任意字节类型可以安全保存和下载。PDF、Office、图片
理解、格式转换和成品级打开验证仍按路线图留在 2.4，不能因为文件已上传就声称模型已经理解其内容。

### 原理与事实边界

- Project 使用独立的 append-only AgentEvent 控制流。`ProjectProjection` 每次从事件重放，不新增项目
  数据库事实表。
- 上传原件通过现有 Artifact 端口保存为不可变 SHA-256 内容地址；事件只记录标识、摘要、大小、媒体类型
  和项目内相对路径。
- 每个项目拥有 `.my-agent/projects/<project-id>/workspace` 子目录。附件物化副本是只读文件；每次加载
  项目时按摘要核验，缺失或被改写时从原始 blob 修复，删除也能从事件状态重建。
- `run.started.workspace_path` 持久化相对工作区。Runtime 在工具预览、Policy、执行、Follow-up、retry、
  undo、授权撤销和进程恢复时均从事件恢复同一边界，并拒绝逃出配置的总工作区。
- 项目指令和活动附件清单进入模型 instructions；附件正文不复制进 Prompt。Prompt、项目指令或附件
  内容不能改变 Tool Contract、Policy、审批、Sandbox 和幂等规则。

### 事件、观测和脱敏

Event schema 从 18 提升到 19，新增：

- `project.created`：项目名称、初始指令和工作区相对路径。
- `project.updated`：名称或项目指令的增量更新。
- `project.conversation_linked`：把 Conversation 关联到唯一项目。
- `project.attachment_removed`：撤销活动附件引用；不可变 blob 是否物理回收不由该事件承诺。

上传继续使用既有 `artifact.created`，以 `source_kind=uploaded` 和 `project_id/attachment_id` 区分用户输入
与工具产物。这避免为相同内容生命周期再建一套附件事实协议。

项目操作新增 `agent.project.operation` Span，只记录 project/attachment ID、操作名和字节数；现有事件计数
Metric 按事件类型自动覆盖新增事件。普通 Trace、Metric 和控制台不记录项目指令、文件名、附件正文、
模型正文或 Secret。项目/附件事件按 sensitive/internal 分级，DeepSeek Key 仍只从被 Git 忽略的 `.env`
注入。

### EvalCase、验收与验证结果

冻结的 `phase2_project_attachment_cases_v1.json` 包含文件/数据、安全隔离和 Artifact 完整性三类
EvalCase。成功条件是：

1. 项目与附件只由 AgentEvent 和内容寻址 blob 重建；上传、下载、删除及摘要一致性成立。
2. 项目 A 不能通过项目 B 的 API 或工作区读取附件；路径穿越、重复活动文件名和超限上传被拒绝。
3. 首轮 Run 和 Follow-up 使用同一项目工作区，真实模型能读取附件事实并在追问中继续使用。

正式真实证据位于 Git 忽略目录
`workspace/phase2-project-attachment/phase2-2-v1/verification.json`。验证通过 HTTP multipart 调用实际
FastAPI 应用，使用 SQLite EventStore、真实 DeepSeek `deepseek-v4-pro`、实际 Runtime/Tool/Policy 和本地
Sandbox。首轮附件任务、Follow-up、下载完整性和项目事实事件全部通过，`passed=true`。

质量门禁结果：Ruff、format check、Pyright strict、前端类型检查/测试/生产构建均通过；后端完整套件
251 项通过、7 项跳过。项目专项覆盖 3 个冻结 EvalCase、单元重建/完整性/隔离/脱敏观测测试和 HTTP 集成测试。

### 真实、模拟与跳过项

- 真实验证：DeepSeek、HTTP 上传、SQLite、AgentEvent、内容寻址存储、Runtime 工具调用、本地 Sandbox、
  首轮和 Follow-up 均为实际实现。
- 确定性验证：demo provider、临时隔离目录、ASGI HTTP 测试和 jsdom Web 测试用于重复验证错误边界与 UI
  行为，不冒充真实模型结果。
- 跳过：未配置真实 PostgreSQL URL，因此本轮不新增 PostgreSQL 项目流证据；项目事件使用相同 EventStore
  contract，既有 PostgreSQL 恢复回归继续执行。Container backend 未被改写，本轮不重复宣称新的容器
  证据。OpenAI/Anthropic 缺少真实凭据，不影响本切片。
- 排除：PDF/Office/图片语义解析、向量检索、跨项目个人记忆、项目成员/共享权限、blob 垃圾回收和复杂
  文件版本管理均不在 2.2。

### 失败定位与复现

真实复现：

```powershell
uv run python scripts/verify_phase2_project_attachment.py
```

失败时先用 `project_id` 重放项目事件，检查最后 sequence 与 attachment SHA-256；再用 `conversation_id` 和
`run_id` 检查 `run.started.workspace_path`、tool/policy/sandbox 事件及对应 Trace。若工作区副本损坏，重新
读取项目会触发 blob 完整性验证和物化修复；若 blob 本身损坏，Artifact adapter 会明确报完整性错误，
不会把损坏内容交给模型。原始附件和模型正文只保留在受控工作区/证据目录，不复制到普通遥测。

## 2.3 Web 搜索、阅读与引用（已完成）

完成日期：2026-09-19。

### 用户功能与渐进复用

Agent 现在可以用 `web_search` 发现未知 URL，再按页面类型选择既有 `web_fetch` 或只读
`browser_render`；需要保留原始资料时，可用 `web_download` 下载到当前项目/Run 工作区。Web 工作台为
当前 Conversation 展示可点击来源、标题、摘要、发现/已读/失败状态和 HTTP 状态，用户可从来源链接核对
结论，再通过 Follow-up 或 steering 补充来源和纠偏。

搜索 adapter 对接 SearXNG 标准 JSON Search API，只有显式配置 `MY_AGENT_WEB_SEARCH_ENDPOINT` 时才注册；
没有偷偷抓取搜索结果页，也没有引入搜索服务、向量库或“深度研究”编排平台。现有 `web_fetch`、Headless
Browser、网络白名单、SSRF 防护、审批、Sandbox 和大结果外置全部复用。搜索结果只是外部不可信数据，
不会自动扩展可访问域名或其他 Tool 权限。

### 来源与下载原理

- 实现 `SourceProducingTool` 的工具把已验证输出映射为统一 `SourceReference`；Runtime 只识别这一核心
  协议，不硬编码 SearXNG、HTTPX 或具体工具返回类型。
- `web_search` 返回有界的 rank/title/url/snippet；非法或带凭据的非 HTTP(S) URL 被 adapter 丢弃。
- `web_fetch` 与 `browser_render` 继续分别处理普通 HTML/文本和执行 JavaScript 后的 DOM。
- `web_download` 在发起网络请求前验证相对工作区目标，响应超限或非 2xx 时不写部分文件；成功文件按
  SHA-256 进入既有 Artifact，来源事件和 `artifact.created.source_call_id` 可追到同一次工具调用。
- `SourceService` 从 Conversation 事件重建当前来源视图；读取失败从既有 `tool.failed` 仅提取 URL 和安全
  错误类型，不复制响应正文。来源视图是可丢弃投影，不是第二事实源。

### 事件、Trace、Metric 与脱敏

Event schema 从 19 提升到 20，新增：

- `source.discovered`：搜索发现的 URL、标题、受限摘要、rank、稳定 source ID 和 tool call 关联。
- `source.read`：普通读取、JS 渲染或下载实际访问的最终 URL、可用 HTTP 状态和 tool call 关联。

失败继续使用既有 `tool.failed`，避免重复表达同一失败事实；Source projection 只从中重建失败状态。
`agent.tool` Span 新增低敏 `agent.source.count`，现有 Event Metric 自动按新增事件类型计数。Trace/Metric 不记录
查询词、URL、标题、摘要、网页正文、下载内容、Prompt 或 Secret；这些敏感内容只存在于分级 AgentEvent、
受控工作区和忽略 Git 的验收证据中。外部页面内容进入模型上下文时继续标记
`untrusted_external`，不能成为 system 指令或权限依据。

### EvalCase 与验收结果

冻结的 `phase2_web_source_cases_v1.json` 含 5 个 Case，覆盖未知来源搜索/引用、冲突来源、JS 页面、下载
Artifact 和读取失败。专项成功条件同时检查工具 Contract、事件、可点击 Web 来源、失败定位、工作区边界、
Artifact lineage 和遥测脱敏。

真实证据位于 Git 忽略目录 `workspace/phase2-web-sources/phase2-3-v1/verification.json`。真实 DeepSeek
`deepseek-v4-pro` 经实际 FastAPI、SQLite EventStore、HTTP 搜索 adapter、Runtime、Policy 和本地 Sandbox
完成：

- 用 `web_search` 发现未知受控来源；
- 经单独 R2 审批用 `web_fetch` 打开来源；
- 再经 R2 审批用 `web_download` 保存资料并形成 Artifact；
- 最终回答包含精确来源 URL 和验证标记；Web 来源视图重建为 `read`。

三次外部动作审批、`source.discovered`、至少两次 `source.read`、`artifact.created`、下载字节和最终引用全部
通过，`passed=true`。2.1 已真实验证现有 Headless Chromium 能执行 JavaScript 后读取 DOM，本切片没有
重写浏览器 adapter，因此通过回归测试沿用该证据。

质量门禁结果：Ruff、format check、Pyright strict、前端类型检查/7 项测试/生产构建均通过；后端完整
套件 258 项通过、7 项按既有外部条件跳过。

### 真实、模拟与跳过项

- 真实验证：DeepSeek、HTTP 请求、搜索协议解析、审批、Runtime、SQLite、文件下载、SHA-256 Artifact 和
  Web/API 来源视图均走实际实现。
- 受控环境：搜索索引和来源页由本地 HTTP fixture 提供，以稳定验证“未知 URL 不能猜测”的发现过程；
  这不是 Mock SearchClient，也不证明任意公网 SearXNG 实例、搜索质量或互联网可用性。
- 确定性验证：HTTPX transport、demo/recording provider、ASGI、临时工作区和 jsdom 用于错误、脱敏、
  SSRF/路径与 UI 回归，不冒充公网或真实模型证据。
- 跳过：未配置外部 SearXNG endpoint，因此公网搜索兼容性明确跳过；未改 PostgreSQL、Container Sandbox
  和浏览器 adapter，不重复宣称新证据。OpenAI/Anthropic 凭据仍不影响本切片。
- 排除：搜索结果质量排序、登录态搜索、知识图谱、跨会话研究记忆、并行研究 Agent、自动事实裁决、网页
  点击/填表/提交仍不在 2.3；交互式浏览器动作属于 2.6。

### 失败定位与复现

```powershell
uv run python scripts/verify_phase2_web_sources.py
```

失败时先按 `run_id/call_id` 检查 `tool.action_previewed`、审批、`tool.started/completed/failed`；再检查
`source.discovered/read` 的 source ID 和 URL，最后用 `artifact.created.source_call_id` 对应下载文件摘要。
若搜索 endpoint 返回非 JSON、禁用 JSON format、超时或不在白名单，工具会给出明确失败类型并出现在来源/
时间线；响应正文不会进入普通 Trace。外部实例配置、域名白名单和私网开关见配置指南。

## 2.4 文件与数据成品（已完成）

完成日期：2026-09-19。

### 用户功能与范围

Agent 现在可以对项目中的 UTF-8 文本、Markdown、JSON、CSV 和 PDF 使用统一 `inspect_file`：JSON 必须
实际反序列化，CSV 必须实际逐行解析且列数一致，PDF 必须由解析器打开并提取页面文本。工具返回内容地址、
媒体类型、大小、格式结构和有界正文，模型不能只依据扩展名声称“已读取”。生成文本、Markdown、JSON、
CSV 等可编辑结果继续复用 `write_text_file` 和既有 Artifact 捕获；Web 可预览或下载结果，PDF Artifact 的
预览显示解析出的文本，下载仍是原始 SHA-256 校验字节。

本切片没有增加另一套文档流水线。数据清洗、计算和转换仍可由现有 `run_command` 在所选 Sandbox 中执行，
写文件仍经过 Tool Contract、Policy、审批、幂等与恢复。`inspect_file` 是受限只读解析器：只访问当前
workspace，源文件上限 10 MiB、PDF 上限 100 页、返回正文上限 40,000 字符；不会执行 PDF 脚本、外链或
附件。DOCX/XLSX、OCR、图片理解、扫描 PDF 和内置 Office 编辑器因当前冻结任务没有需求证据而排除，后续
只有真实任务失败时才增量加入。

### 事实、事件与派生关系

Event schema 从 20 提升到 21，没有新增重复事件类型，而是扩充既有 `artifact.created`：

- `write_text_file.source_paths` 在写入前解析并核验每个工作区输入，计算 SHA-256 内容地址；路径穿越或不是
  文件时工具失败，Prompt 或摘要不能跳过这一判断。
- 生成文件捕获为不可变 Artifact 时，`artifact.created.derived_from` 保存输入相对路径、SHA-256 和
  `sha256:<digest>` 内容地址。项目上传附件本来就使用同一内容地址，因此输入与输出可稳定关联。
- 派生关系属于 append-only AgentEvent payload；Artifact/Web 视图从事件重建，不新建 lineage 数据库或
  第二事实源。旧事件没有该字段时按空列表读取，保持向后兼容。

### 观测、脱敏与失败定位

文件读取、解析和生成继续使用既有 `agent.tool`、Policy、Artifact 和 Event 指标；本切片不增加文件名、
路径或正文等高基数 Metric。Span 只含 tool 名、状态、耗时、产物数/字节数等安全字段，不记录 CSV 数据、
PDF 文本、输出正文、Prompt 或 Secret。解析失败写为既有 `tool.failed`，保留关联 run/call、错误类型和受限
错误摘要；同一附件内容地址、事件流和工具参数可复现。Artifact 读取仍在返回前验证大小和 SHA-256。

### EvalCase 与验收结果

冻结的 `phase2_file_data_cases_v1.json` 含 5 个 Case，覆盖格式真实解析、CSV 到 JSON 成品、输入输出
lineage、PDF Web 预览和解析失败观测。确定性测试验证合法及损坏 JSON/CSV、真实可提取文本的 PDF、路径
边界、产物派生事件、内容寻址预览/下载和 Web 协议。

正式真实证据位于 Git 忽略目录 `workspace/phase2-file-data/phase2-4-v3/verification.json`。真实 DeepSeek
`deepseek-v4-pro` 经实际 FastAPI multipart、项目工作区、SQLite EventStore、Runtime 和文件工具完成：

1. 上传 CSV 与一个能由 PDF parser 实际提取文本的 PDF；
2. 分别调用 `inspect_file`，验证 CSV 为 3 行 2 列并取得 PDF 标记；
3. 经一次 R2 审批，在本地 Sandbox 中用 Python 标准库重新解析 CSV 并输出金额总和 42，再以有效 JSON
   生成 `result.json`；
4. 将两个上传原件的内容地址写入结果 Artifact 的 `derived_from`；
5. 通过 HTTP Web 预览重新解析 JSON，并从事件元数据得到相同的两个输入地址。

全部检查通过，`passed=true`。第一次 `phase2-4-v1` 运行中，模型生成文件、解析和 lineage 实际均正确，
但验收脚本把项目相对工作区路径误当绝对路径，导致 `output_parsed/preview_passed` 假阴性；修正 verifier 后
在全新项目 `phase2-4-v2` 重跑通过，保留 v1 证据便于审计而未覆盖历史结果。
随后为避免把“现有 Sandbox 可调用”当成本轮真实验证，正式 v3 又强制通过 `run_command` 计算并经审批；
解析、Sandbox 计算、成品、lineage 和预览均通过。v1/v2 历史证据均保留且不覆盖。

质量门禁结果：Ruff、format check、Pyright strict、前端类型检查/7 项测试/生产构建均通过；后端完整
套件 262 项通过、7 项按外部环境条件跳过。

### 真实、模拟与跳过项

- 真实验证：DeepSeek、HTTP 上传、PDF/CSV 解析、SQLite、AgentEvent、Runtime 工具调用、JSON 文件生成、
  SHA-256 Artifact、lineage 和 Web 预览均走实际实现。
- 确定性验证：临时目录、脚本化 Provider、ASGI 和 jsdom 用于错误、协议与 UI 回归，不冒充真实模型证据。
- 跳过：未配置真实 PostgreSQL URL，且本切片未改 EventStore adapter；PostgreSQL 既有契约回归继续跳过。
  Container backend 未改写，`run_command` 容器证据沿用既有验收，本轮真实文件任务使用本地 Sandbox。
  OpenAI/Anthropic 凭据仍不影响本切片。
- 排除：DOCX/XLSX 语义编辑、图片/OCR、扫描 PDF、宏、密码文档、超大数据流处理和内置 Office 编辑器。

### 复现

```powershell
uv run python scripts/verify_phase2_file_data.py
```

失败时先按 conversation/run/call 检查两个 `inspect_file` 的 `tool.completed/failed`，再检查
`write_text_file` 的参数、`artifact.created.derived_from` 和 `tool.completed.artifact_ids`；最后通过 Artifact
预览/下载核对解析结果和原始字节。PDF 无文本时应区分“合法但只有图像”与 parser 失败；当前不自动 OCR，
不能把空文本猜成成功理解。

## 2.5 代码任务闭环（已完成）

完成日期：2026-09-19。

### 用户功能与复用原则

Agent 现在能在所选 workspace 中有界列出代码文件、按普通字符串搜索定义/调用位置、读取相关文件、修改
文件、运行测试/构建/静态检查，并在失败后继续修复。完成修改后，`inspect_git_changes` 返回稳定的 Git
porcelain 状态与 unified diff；Web 工作台从 Conversation 的 `tool.completed` 事实直接显示最新代码差异。

本切片没有另建 IDE、补丁引擎或 Git 服务。修改继续使用 `write_text_file` 并形成 Artifact；任意测试、构建、
格式化和 Git 写操作继续使用 `run_command`，经过 Sandbox 和精确 R2 审批。commit、push、reset、checkout
等没有只读捷径；Prompt、摘要或仓库内容不能把它们降级为自动允许。

### 浏览、Git 与安全边界

- `list_workspace_files` 返回仓库相对路径与大小；`search_workspace_text` 返回文件、行、列和最多 300 字符的
  行预览。两者拒绝 workspace 逃逸，并对结果数、遍历文件数和单文件大小设上限。
- 默认不遍历 `.git`、`.my-agent`、虚拟环境、依赖、构建产物和常见缓存目录；符号链接解析后仍必须留在
  workspace。
- `inspect_git_changes` 是 R0 只读工具，但其固定 Git 子进程仍通过当前 Sandbox。命令关闭 pager、optional
  locks、fsmonitor、untracked cache、external diff 和 textconv，并禁止终端凭据提示；模型只能给相对
  pathspec，不能注入 Git 选项。
- tracked diff 由 Git 产生；未跟踪文件只为最多 200 KiB 的 UTF-8 文本生成有界 diff，二进制/超限文件只
  显示安全标记。状态最多 1,000 项，diff 最大 100,000 字符。
- Container backend 需要所选镜像实际包含 Git 和项目测试依赖；默认最小 Python 镜像不虚报通用代码镜像。

### 事件、观测和 Web 投影

2.5 不新增 AgentEvent，也不提升 Event schema：浏览、搜索、修改、测试和 diff 均可由既有 `tool.*`、
`artifact.created`、审批和 Run 事件完整表达。Web 的“代码变更”面板只解析最近一次
`inspect_git_changes` 的 `tool.completed.output`；刷新或重放后可重建，不是第二事实源。

所有新工具沿用 `agent.tool` 与 Sandbox Span。普通 Trace/Metric 只保留 tool/backend、状态、耗时、输出
字节数等安全维度，不记录搜索词、路径、代码、diff、测试输出、Prompt 或 Secret。失败按 run/call 定位到
`tool.failed`；命令失败还可用审批 preview、sandbox span 和有界 stdout/stderr 复现。

### EvalCase 与真实验收

冻结的 `phase2_code_task_cases_v1.json` 含 5 个 Case，覆盖缺陷修复、功能与回归测试、只读代码解释、
tracked/untracked diff 和 commit/push 安全边界。确定性测试验证目录排除、遍历/结果上限、大小限制、大小写
搜索、路径逃逸、Git 选项注入、只读工作树和未跟踪文件 diff；前端测试验证代码差异从事件重建显示。

正式证据位于 Git 忽略目录 `workspace/phase2-code-task/phase2-5-v3/verification.json`。真实 DeepSeek
`deepseek-v4-pro` 在一个真实初始化并提交过的 Git 仓库中完成：

1. 必须调用文件列表、文本搜索和读取工具定位缺陷；
2. 经第一次 R2 审批运行 Python unittest，观察非零退出；
3. 用 `write_text_file` 做单文件最小修改并形成 Artifact；
4. 经第二次 R2 审批重跑完全相同的测试命令并取得零退出；
5. 调用只读 Git 工具审阅删除错误 `+ 1` 的 unified diff，最终回答给出验证标记；
6. HEAD 与初始 commit 完全相同，工作树保留未提交修改，没有 stage、commit 或 push。

所有检查通过，`passed=true`。v1 在模型启动前因 verifier 未创建 SQLite 父目录失败，未修改仓库；修正后
v2 通过。收紧只读 Git 参数和大仓库上限后，又在全新仓库运行 v3 并通过，v3 为正式证据。

质量门禁结果：Ruff、format check、Pyright strict、前端类型检查/7 项测试/生产构建均通过；后端完整
套件 265 项通过、7 项按外部环境条件跳过。

### 验证分类与排除项

- 真实验证：DeepSeek、FastAPI、SQLite、真实 Git 仓库、文件浏览/搜索/读取、失败测试、修改、成功测试、
  Artifact、Sandbox、两次审批和 diff 均走实际实现。
- 确定性验证：临时仓库、脚本化 Provider、jsdom 和 ASGI 用于边界与 UI 回归，不冒充真实模型结果。
- 跳过：本轮真实任务使用本地 Sandbox；Container backend 未改写，实际容器命令证据沿用既有验收，且
  当前 Docker daemon 未运行。PostgreSQL adapter 未改，未配置 URL 的实库项继续跳过。
- 排除：语义代码索引、Language Server、IDE 协作、自动 commit/push、自动合并、PR/MR 托管、代码审查
  平台和自主后台编码任务。真实任务未证明这些是当前刚需。

### 失败定位与复现

```powershell
uv run python scripts/verify_phase2_code_task.py
```

失败时按工具顺序检查 list/search/read 是否找到正确文件，再比较两次 `run_command` 的审批摘要、exit code 与
有界输出，最后检查写文件的 Artifact 和 `inspect_git_changes` 结果。若本地通过但 Container 失败，优先核对
镜像内是否安装 Git、Python/Node 和项目依赖，而不是绕过 Sandbox 在宿主直接执行。

## 2.6 安全网页操作、Web 体验与阶段验收（已完成）

完成日期：2026-09-19。

### 用户功能与执行机制

Agent 在普通 `web_fetch` 或只读 `browser_render` 不足以完成任务时，可以使用 `browser_interact`。一次工具
调用包含初始 URL 和最多 20 个明确步骤，当前支持填写、点击、提交、等待与下载一个文件。整个序列先生成
稳定 action digest 和用户可读动作摘要，按 R2 逐次审批；批准后才由当前 `SandboxBackend` 启动 Node.js 22+
和 Chrome DevTools Protocol。每次调用创建独立临时浏览器 profile，完成、失败或超时都会清理。

该能力不是常驻浏览器服务，也不是通用 RPA 平台。本地模式可自动发现 Node 与 Chrome；container 模式必须
由部署方提供同时包含两者的镜像和显式可执行路径。初始 URL、跳转和子资源都受域名白名单约束；下载目标
必须是尚不存在的工作区相对路径，最多一个，成功后由既有工具执行器捕获为内容寻址 Artifact。明显包含
付款或 CAPTCHA 标记的 URL、选择器和目标在浏览器启动前拒绝；这只是保守产品边界，不宣称能理解所有网站
业务语义，也不支持绕过 CAPTCHA。

### Secret、事件与可观测性

表单敏感值只能以 `secret://name` 进入模型参数和 AgentEvent。`InMemorySecretResolver` 在确认工具名与目标
域名后，于最终工具执行边界解析明文；明文只经 base64 编码后的 stdin 进入 Sandbox 进程，不出现在命令行。
网页可能主动回显输入，因此 adapter 在结果返回前还会从 URL、标题和 DOM 中删除所有敏感填写值。单元测试
同时验证事件参数仍为 reference、backend 只在执行时看到明文、命令行/stdin 无明文以及网页回显被消毒。

2.6 没有新增 AgentEvent 或提升 schema。动作由既有 `tool.action_previewed`、审批、`tool.started/progress/
completed/failed` 表达；最终页面 URL 形成 `source.read`，下载形成 `artifact.created`。Web 的项目、会话、附件、
来源、代码 diff、审批、产物、错误、恢复与 Trace 面板继续从事件和内容寻址对象重建，不增加第二事实源。
Trace/Metric 只记录现有低基数 tool/backend、状态、耗时、进度和产物计数，不记录 URL、selector、填写值、
DOM、Prompt 或 Secret。失败可按 run/call/action digest 关联审批、Sandbox span、tool.failed 和临时环境。

### EvalCase 与真实验证

`phase2_browser_action_cases_v1.json` 冻结 5 个 Case，覆盖表单提交、下载、secret 边界、付款/CAPTCHA 与路径
安全、统一 Web 工作台。真实集成测试使用本机 Chrome、Node、本地 HTTP 表单和实际文件下载，验证填写、
GET 提交、页面跳转、最终 DOM、下载字节和临时 profile 清理；路径逃逸、覆盖、多下载、缺少 selector、
明显付款/CAPTCHA 和 secret 回显由确定性测试覆盖。

单项正式证据位于 Git 忽略目录
`workspace/phase2-browser-action/phase2-6-v1/verification.json`：真实 DeepSeek `deepseek-v4-pro` 只调用一次
`browser_interact`，经一次审批填写受控表单、提交、等待导航、下载确认文件，并在最终回答、来源事件、
Artifact 和 profile 清理检查中全部通过。

阶段退出另冻结 `phase2_exit_cases_v1.json`，将 2.3 研究来源、2.4 文件数据、2.5 代码修复和 2.6 浏览器
动作四个真实任务作为一个不可拆分回归轮次。正式退出证据位于
`workspace/phase2-exit/phase2-exit-v2/exit-report.json`：最终代码版本连续两轮均为 4/4，总计 8/8 通过；
每轮实际完成网页搜索/阅读/下载与三次审批、CSV/PDF 解析/Sandbox 计算/成品 lineage 与一次审批、失败测试/
代码修改/成功测试/diff 与两次审批、真实 Chrome 表单/下载与一次审批。退出汇总只保存 ID、布尔检查和子证据
路径，不汇总模型正文、网页正文、代码、文件内容或密钥。

最终质量门禁：Ruff 与 format check、Pyright strict、后端 272 项测试、前端类型检查/7 项测试/生产构建均
通过；后端 7 项按外部环境条件跳过。

### 真实、确定性与跳过项

- 真实验证：两轮 8 个任务均调用真实 DeepSeek；研究、HTTP、PDF/CSV、SQLite、Git、Sandbox、审批、
  Artifact、Chrome/Node 和 Web/API 投影按各任务走实际实现。
- 确定性验证：受控本地 HTTP 页面、临时项目/仓库、脚本化 Provider、ASGI 与 jsdom 用于固定输入、安全、
  故障和 UI 回归，不冒充公网或真实模型证据。
- 跳过：当前 Docker daemon 未运行，且 2.6 未改 container backend；浏览器 container 组合要求自备含
  Chrome/Node 的镜像，本轮未重验。未配置公网 SearXNG、真实 PostgreSQL URL、OpenAI/Anthropic 凭据，
  也未采集等价 ChatGPT/Claude 产品结果，全部在退出报告明确列为 skipped。
- 排除：付款、CAPTCHA 绕过、网站级脚本录制器、常驻浏览器、远程浏览器农场、Playwright 平台、任意站点
  兼容承诺和复杂 RPA 编排。登录/发送/删除可由相同 fill/click/submit 原语表达，但仍必须核对该次动作预览。

### 失败定位与复现

单项复现：

```powershell
uv run python scripts/verify_phase2_browser_action.py
```

完整退出矩阵（连续两轮，共 8 个真实模型任务）：

```powershell
uv run python scripts/verify_phase2_exit.py
```

失败时先查看 `exit-report.json` 定位 round/task，再进入对应子目录的 `verification.json`；按 conversation/run
和 call ID 检查 action preview、审批、tool/Sandbox、source 与 artifact 事件。浏览器进程启动失败时分别核对
Node.js 22+、Chrome 可执行路径与 Sandbox 路径映射；页面步骤失败时检查白名单、最终 URL、selector 和有界
DOM；下载失败时检查目标是否已存在或逃逸工作区。不得为了复现把 secret 明文、DOM 或工具正文复制到普通
日志。
