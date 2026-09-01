# 路线图与当前边界

## Phase 0：可运行内核（已完成）

已经实现：

- 自研多轮循环和最大轮数停止；
- 统一模型、工具、策略、Sandbox、事件存储协议；
- 事件重放、暂停、批准/拒绝和恢复；
- Demo 与 OpenAI Responses Provider；
- SQLite/PostgreSQL 事件存储 adapter；
- CLI、HTTP、流式事件；
- 文件、Echo、命令工具；
- 本地受限 Sandbox；
- 自动测试和 SDK 对照组骨架。

完成记录见 [Phase 0 完成记录](phase-0-completion.md)。

## Phase 1：上下文与可靠性（已完成）

- Token 估算与可配置压缩触发器；
- 将压缩输入范围、Prompt 版本、摘要和验证结果写入 `context.compacted`；
- 压缩前后任务回归集，测量事实丢失和指令漂移；
- Provider 重试、退避、限流、超时与错误分类；
- 工具参数 JSON Schema 运行时校验；
- 副作用工具幂等键和恢复防重；
- 正式数据库迁移与 PostgreSQL 并发锁。

完成记录见 [Phase 1 完成记录](phase-1-completion.md)。

## Phase 2：强 Sandbox 与记忆（下一阶段）

- Docker/Podman 或微虚拟机 backend；
- 网络、资源、挂载和生命周期策略；
- 可查看、可编辑、可删除的长期记忆实现；
- 记忆写入审批、来源和过期策略；
- 全文检索优先，向量检索作为可选 adapter。

## Phase 3：调度、多 Agent 与评测平台

- Run lease、队列、定时任务、取消和心跳；
- 子 Agent 作为普通工具调用，先建立清晰输入输出和预算；
- 自研、OpenAI Agents SDK、LangGraph 等配对评测；
- 失败聚类、回放 UI、成本/延迟面板。

## Phase 4：产品体验

- 桌面或 Web 工作台；
- 权限预览、文件 diff、事件时间线和恢复入口；
- Tool/Skill 安装和签名；
- 稳定 API、版本兼容和发布流程。

## 不提前做的事

- 不在任务语义尚不稳定时先做复杂多 Agent 拓扑。
- 不默认把所有历史向量化并永久保存。
- 不把本地进程 runner 宣称为安全容器。
- 不因为用了成熟 LLM SDK，就宣称上下文、恢复和安全已经完成。
