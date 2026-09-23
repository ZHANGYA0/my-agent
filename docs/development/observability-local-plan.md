# my-agent 可观测方案：纯本地 + Web 工作台

状态：**L1 已实施（Phase 3 后当前产品合同）**

更新日期：2026-09-21
适用范围：本地 TUI、HTTP/Web Runtime

## 结论

Trace 可观测以 **本机 AgentEvent + RecentSpan** 为主，通过 **Web Workbench**（`my-agent serve` → `http://127.0.0.1:8000`）展示。

不引入 Langfuse / OTLP / 外部 SaaS。目标是：**单次 Run 出问题能快速定位阶段、耗时和错误类型，方便优化 Prompt、工具与流程**。

这是 TUI-first 产品方向确定后的收敛，不否认 Phase 1 曾经完成过 OTLP 与 Web 控制面的真实验收；
当前没有集中观测后端和 Web 双重交互入口的需求，因此移除其运行依赖，避免维护两套产品界面。

## 架构

```mermaid
flowchart LR
    RT[Runtime] --> EVENTS[(AgentEvent)]
    RT --> OTEL[OTEL Span]
    OTEL --> RECENT[RecentSpanStore]
    EVENTS --> API[FastAPI /v1/timeline]
    RECENT --> API2[FastAPI /v1/observability]
    API --> WEB[Web Workbench]
    API2 --> WEB
```

## Web 面板（L1，只读观测）

Workbench 仅提供观测能力，不含 Agent 运行、审批、纠偏或项目管理。Agent 请通过 TUI / CLI 运行。
页面默认不读取 `restricted` 事件；用户显式打开开关并刷新后，才展示动作预览、diff 等受限本机事实。

| 面板 | 说明 |
|------|------|
| 会话加载 | 搜索历史或输入 conversation ID |
| 概览 Metrics | 状态、事件、Token、费用、会话耗时、Trace 错误数 |
| 阶段延迟 | Run / Model / Tool 等 span 的 count、error、P50/P95 |
| Trace 树 | 按 `parent_span_id` 层级展示，含 offset、耗时、低敏 attributes |
| 运行时间线 | AgentEvent 事实时间线 |
| 来源 / Artifacts | 只读预览与下载 |

阶段指标由当前进程的有界 RecentSpan 和 AgentEvent 派生；它们不是长期时序数据库，进程重启后旧会话
仍可从 AgentEvent 重建执行链，但旧 Span 的 P50/P95 不保证保留。

## 配置

```text
MY_AGENT_TELEMETRY_ENVIRONMENT=local
MY_AGENT_TELEMETRY_SAMPLE_RATIO=1.0
MY_AGENT_TELEMETRY_AUDIT_CONSOLE_ENABLED=false
```

## 后续（可选）

- L2：Run 级事件 ↔ Span 点击关联
- L3：长 Run 运行中 poll 刷新 Trace
- L4：TUI `/diagnostics` 文本摘要

## 变更记录

### 2026-09-21 — 移除 Langfuse，增强 Web 本地面板

**决策：** 纯本地可观测；删除 Langfuse SDK 与相关配置。

**删除：**

- `observability/langfuse_bridge.py`
- `tests/unit/test_langfuse_bridge.py`
- `tests/integration/test_langfuse_telemetry.py`
- `scripts/verify_langfuse_telemetry.py`
- `docs/development/observability-langfuse-plan.md`
- `pyproject.toml` 中 `langfuse` 依赖

**Web（L1）：**

- `web/src/traceObservability.ts` — Trace 树与 latency 选择
- `App.tsx` — 阶段延迟表、Trace 树、错误计数、attributes 折叠
- `styles.css` — 新面板样式

**后端：**

- `observability/sdk.py` — 仅 RecentSpan + 本机 OTEL
- `settings.py` / `bootstrap.py` — 移除 `langfuse_*` 配置
