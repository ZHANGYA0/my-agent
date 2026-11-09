# 文档总览

评测结果入口：[全题集评测结果汇总](development/benchmark-results-2026-11-09.md)。包含 GAIA 与 Terminal-Bench 的历史最佳成绩、原始单批成绩和证据清单。

如果你第一次进入项目，建议按下面顺序阅读：

1. [根目录 README](../README.md)：知道项目是什么，并在三分钟内运行。
2. [技术调研与选型](research/agent-technology-selection.md)：理解为什么自研 Runtime、为什么 Python、
   为什么 OpenAI Agents SDK 只做对照组。
3. [从用户会话到最终输出](architecture/conversation-to-output-guide.md)：从一条用户消息出发，
   理解 Conversation、Run、Turn、Event 以及各模块的职责。
4. [架构总览](architecture/overview.md)：理解一次运行如何穿过各模块。
5. [领域词汇与命名约定](architecture/domain-language.md)：区分 Conversation、Context 和模型输入。
6. [`run()` 调用时序图](architecture/run-sequence.md)：快速掌握一次调用及其工具、审批分支。
7. [Agent 状态管理](architecture/state-management.md)：从基础概念理解 Event、State、Reducer 和状态转换。
8. [大型工具结果管理](architecture/large-tool-result-management.md)：理解大结果外置、检索、分页和上下文控制。
9. [代码阅读指南](development/code-reading-guide.md)：跟随一次工具调用阅读核心源码。
10. [事件、状态与暂停恢复](architecture/events-and-state.md)：理解可追溯性的工程实现。
11. [配置说明](guides/configuration.md)：切换 Provider、数据库和权限默认值。

扩展项目时阅读：

- [本地 Skill：安装、编写与按需加载](guides/skills.md)
- [模块职责与依赖规则](architecture/modules.md)
- [领域词汇与命名约定](architecture/domain-language.md)
- [`run()` 调用时序图](architecture/run-sequence.md)
- [Agent 状态管理](architecture/state-management.md)
- [大型工具结果管理](architecture/large-tool-result-management.md)
- [增加模型 Provider](guides/add-model-provider.md)
- [增加工具](guides/add-tool.md)
- [Coding Agent 工具设计：以 pi 的四个工具为例](research/coding-agent-tools-pi.md)
- [沙箱与权限](guides/sandbox-and-permissions.md)
- [测试策略](development/testing.md)
- [调试指南](development/debugging.md)
- [Web 网络访问与拒绝反馈修复](development/web-fetch-network-policy-2026-10-18.md)
- [ScienceDirect 当前访问复测](development/sciencedirect-current-access-2026-10-18.md)
- [ScienceDirect 浏览器会话差异对照](development/sciencedirect-browser-comparison-2026-10-18.md)
- [浏览器会话连续性与人工接管改造](development/browser-session-handoff-2026-10-18.md)
- [工具分页字符统计与保守简化](development/tool-paging-metadata-2026-10-18.md)
- [代码阅读指南](development/code-reading-guide.md)
- [项目路线图](development/roadmap.md)
- [Phase 0A 核心内核完成记录](development/phase-0a-completion.md)
- [Phase 0B 可靠性基础能力记录](development/phase-0b-reliability.md)
- [Phase 1 每天可用的单 Agent 实施记录](development/phase-1-daily-agent.md)
- [Phase 2 通用智能体任务能力实施记录](development/phase-2-general-agent.md)
- [Phase 2 通用智能体功能说明](development/phase-2-general-agent-readable.md)
- [Phase 2 退出报告](development/phase-2-exit-report.md)
- [贡献指南](../CONTRIBUTING.md)

文档中的“已实现”“下一阶段”和“目标形态”会明确区分，避免把接口骨架误读为完整能力。
