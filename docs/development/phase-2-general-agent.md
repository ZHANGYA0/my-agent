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
