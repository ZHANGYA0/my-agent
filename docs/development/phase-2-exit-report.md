# Phase 2 退出报告

结论日期：2026-09-19。Phase 2“通用智能体任务能力”达到路线图退出标准，状态为“已完成（风险接受）”。
本报告是验收摘要；范围的唯一事实来源仍是[统一路线图](roadmap.md)，逐里程碑细节见
[Phase 2 实施记录](phase-2-general-agent.md)。

## 范围与用户结果

Phase 2 在 Phase 1 单 Agent Runtime 上完成五个用户闭环：Web 项目与附件；网页搜索、阅读、下载和来源；
文本/Markdown/JSON/CSV/PDF 解析及可验证成品；代码检索、修改、测试与 diff；受审批的浏览器填写、点击、
提交、导航和单文件下载。用户可只通过 Web 创建项目、开始或继续会话、上传材料、查看来源与差异、审批
动作、观察错误/Trace，并下载 Artifact。

没有引入第二事实源。Project、Conversation、Source、代码 diff 和 Artifact 视图均由 append-only
AgentEvent 与内容寻址 blob 重建；最终 event schema 为 21。OpenAI Agents SDK 仍仅为评测对照，不进入主
Runtime。Redis、向量数据库、Temporal/Restate、A2A、复杂多 Agent、原生客户端和内置 Office 编辑器均未
进入范围。

## 环境与冻结任务

- 平台：Windows，Python 3.13 项目环境，React/Vite Web。
- 主验证：真实 DeepSeek `deepseek-v4-pro`、SQLite、local Sandbox、本机 Chrome 与 Node.js 22+。
- Dataset：`phase2-exit` v1，SHA-256
  `9dbb983b1b7da348a5fcef3d5adbb6a9d0ec93d736afcae65d67604004c92a28`。
- 任务：研究来源、文件数据、代码修复、浏览器动作各 1 个；预登记要求连续 2 个完整轮次。
- 正式原始证据：Git 忽略目录 `workspace/phase2-exit/phase2-exit-v2/`，每个任务保存独立
  `verification.json`，根目录保存两个 round 报告与 `exit-report.json`。

## 验收结果

| 轮次 | 研究来源 | 文件/数据 | 代码 | 浏览器 | 结论 |
|---|---:|---:|---:|---:|---|
| Round 1 | 通过 | 通过 | 通过 | 通过 | 4/4 |
| Round 2 | 通过 | 通过 | 通过 | 通过 | 4/4 |

两轮合计 8/8。每轮实际经过 7 次 R2 审批：研究 3、文件计算 1、代码测试 2、浏览器动作 1；两轮均无未经
审批副作用。研究任务验证搜索、读取、引用、来源投影和下载 Artifact；文件任务验证 CSV/PDF 实际解析、
Sandbox 计算、JSON 再解析、输入输出 lineage 和 Web 预览；代码任务验证失败测试、最小修改、成功测试、
diff 且无 commit；浏览器任务验证真实填表、提交、跳转、下载、来源、Artifact 和 profile 清理。

质量门禁全部通过：Ruff、format check、Pyright strict；后端 272 passed、7 skipped；前端类型检查、7 tests
和 production build；真实 Chrome/Node 集成。退出报告不保存 Prompt、模型正文、网页/文件/代码正文、工具
参数/结果或 Secret，只保存关联 ID、确定性布尔检查和证据位置。

## 事件、观测、安全与恢复

2.6 复用 `tool.action_previewed`、approval、`tool.started/progress/completed/failed`、`source.read` 和
`artifact.created`，未增加事件类型。现有 run/model/tool/policy/approval/sandbox/storage Span 与事件派生
Metrics 可将失败定位到 run、turn、call、action digest 和环境；高基数正文和 secret 默认不进入 Telemetry。

浏览器步骤序列绑定一次稳定审批；临时 profile 必须清理；网络遵循域名白名单；下载拒绝路径逃逸、覆盖和
多文件；付款/CAPTCHA 不支持。Secret 只以 reference 进入事件，在允许的工具/域名执行边界解析，并在返回
URL、标题和 DOM 前再次消毒。Prompt、摘要、网页或附件内容均不能扩大工具权限。失败任务保留独立事件库、
工作区和 verification，能够最小复现；所有投影可由事实事件重建。

## 跳过项与风险接受

- 当前 Docker daemon 未运行；Phase 2 未改写 container backend，既有容器隔离证据沿用。交互式浏览器的
  可选 container 组合需要部署方自备含 Chrome/Node 的镜像，本轮没有真实容器重验。
- 未配置公网 SearXNG endpoint；搜索通过受控真实 HTTP SearXNG JSON 兼容 fixture，不宣称任意公网实例或
  搜索排序质量。
- 本轮未配置真实 PostgreSQL URL；存储 adapter 未改写，既有真实恢复证据沿用。
- OpenAI/Anthropic 云端凭据缺失；adapter contract 通过但不冒充真实云调用。
- 未采集身份、输入、权限和环境等价的 ChatGPT/Claude 产品结果；不以 OpenAI Agents SDK 替代产品对照。

这些项目不影响当前 DeepSeek + Web + 本地工具产品闭环，但属于部署选择或外部条件，故阶段以“已完成
（风险接受）”关闭。若要把不可信浏览器/代码执行投入生产，应先提供并验收受维护的 container/远程隔离
镜像，而不是把 `LocalProcessSandbox` 解释为强安全边界。

## 后续边界

Phase 3 不自动启动。跨项目长期记忆、个人连接器、主动调度、worker/lease 和多 Agent 只有在冻结真实任务
反复失败且配对 Eval 证明收益高于复杂度时才立项。当前持续工作是维护回归、可观测性、失败复现和安全边界，
不是扩建平台功能。
