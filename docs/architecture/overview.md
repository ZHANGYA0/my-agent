# 架构总览

## 设计目标

本项目采用模块化单体：部署时是一个 Python 应用，代码上则有清晰模块边界。这样既保留个人开发
阶段的简单性，也允许未来把模型网关、Sandbox worker 或调度器拆成独立服务。

四条最高优先级原则：

1. 核心行为透明：循环、压缩 Prompt、权限规则和状态变化都能看到。
2. 高内聚：一个模块只拥有一类变化原因。
3. 低耦合：跨模块只依赖领域模型和 Protocol，不依赖具体框架类型。
4. 事件优先：运行中的事实先落事件，当前状态通过重放得到。

## 运行时数据流

```text
CLI / HTTP
    │
    ▼
Application Service
    │
    ▼
AgentLoop ───────→ ContextBuilder ───────→ ModelProvider
    │                                      │
    │                                      └─ OpenAI / Demo / future adapters
    │
    ├─→ PolicyEngine ─→ ToolExecutor ─→ ToolRegistry
    │                                  ├─ files
    │                                  ├─ echo
    │                                  └─ command → SandboxBackend
    │
    └─→ EventStore ─→ SQLite / PostgreSQL
```

`AgentLoop` 不知道 FastAPI、OpenAI、SQLAlchemy 或操作系统进程的具体类型。具体实现只在
`composition/bootstrap.py` 中装配。

## 为什么不用 LangGraph 作为主循环

LangGraph 适合需要现成图编排、checkpoint 和生态集成的项目，但主循环交给它后，最关键的状态
推进语义会受框架约束。本项目的核心价值恰好是研究并优化这部分，因此自己实现状态机。

未来可以做 LangGraph adapter 或对照组，但它不能成为核心层的必需依赖。

## 为什么 OpenAI Agents SDK 只做对照组

SDK 已封装循环、工具回填、handoff、guardrail、session 和 tracing，适合快速交付业务 Agent。
但这些封装会减少本项目在循环策略、事件语义、上下文压缩与恢复行为上的控制空间。

对照组保留在 `baselines/openai_agents/`，用于相同任务、模型和工具下的配对评测。对照组表现更好
时，应分析并吸收机制，而不是为了“自研”拒绝成熟做法。

## 组合根

`composition/bootstrap.py` 是唯一知道所有具体实现的地方。切换数据库、模型或 Sandbox 时应修改
组合根或配置，而不是修改领域模型和 AgentLoop。
