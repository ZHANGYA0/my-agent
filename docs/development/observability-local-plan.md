# my-agent 可观测方案：纯本地 + Web 工作台

> 历史方案。自研工作台已下线，当前入口与数据迁移说明见 [Phoenix 使用指南](../guides/phoenix.md)。

更新日期：2026-10-17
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

2026-10-18：新增“普通会话 / GAIA 评测”入口，GAIA 独立事件库通过只读索引接入。
支持按批次核验已保存执行事实、大正文按需读取、完整事件下载，详见
[GAIA 历史记录接入](gaia-record-observability-2026-10-18.md)。

2026-10-18：界面已改为“会话列表 → Run / 步骤索引 → 单步骤详情”；API 收发、Trace、文件和原始记录通过标签切换。
桌面各面板独立滚动，窄屏分层切换；不再默认展开所有阶段。过程与验证见
[工作台易用性改进](observability-workbench-ux-2026-10-18.md)。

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
| 实际 API 收发记录 | 每次物理 HTTP 尝试的请求、返回、错误、关联 ID；含 SDK 重试，支持跨评测库检索、正文分页与下载 |

阶段指标由当前进程的有界 RecentSpan 和 AgentEvent 派生；它们不是长期时序数据库，进程重启后旧会话
仍可从 AgentEvent 重建执行链，但旧 Span 的 P50/P95 不保证保留。

实际 API 收发另外保存在用户目录 `.my-agent/api-exchanges/exchanges.sqlite3`，不受 RecentSpan
淘汰影响。可通过 `MY_AGENT_API_CAPTURE_DIRECTORY` 指定归档目录；同一目录让工作台与独立 GAIA
工作进程共享索引。记录不进入 Agent 上下文，API Key/Cookie 等在写入前剔除。详细边界、故障现场
及验证结果见 [实际 API 收发观测实施记录](api-exchange-observability-2026-10-17.md)。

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
