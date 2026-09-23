# Phase 1 SLI/SLO v1

状态：**Phase 1 历史合同，已用于阶段退出验收**。本文保留当时门槛，不把单元测试、Demo Provider
或一次运行冒充生产达标证据。

> 历史说明：本合同随 Phase 1 的 OTLP exporter 制定并已用于当时退出验收。Phase 3 后当前产品改为
> 纯本地 AgentEvent + RecentSpan，OTLP 泄漏与 exporter 影响两项仅在未来重新启用外部 exporter 时恢复为
> 当前发布门禁；本机脱敏和“观测失败不影响 Runtime”约束继续有效。

## 统一口径

- 观测窗口：每次冻结的 30 个真实任务回归为一个窗口；趋势至少保留最近两次相同 Dataset 版本、
  Runtime 版本和 Provider 配置的窗口。
- 最小样本：任务类 SLI 每窗口至少 30 个 canonical attempt；交互延迟类至少 30 次对应操作；安全和
  重复副作用为零容忍，不设最小样本豁免。
- 数据源：AgentEvent 与版本化 Eval Repository 是结论事实；OTLP Trace/Metrics/Logs 和 Web 面板是
  可丢弃观测投影。二者不一致时，以事件重放为准并登记观测完整性故障。
- 排除规则：预登记的 Provider 全局故障、测试环境不可用和用户主动取消单独分类，不能静默删除；
  changed-input 创建新 Case 版本，同输入重试创建新 Attempt。所有排除必须保留原始 attempt。
- 负责人：本地 Runtime 维护者；安全阻断需要仓库所有者明确接受风险才可限期豁免。

## 首版目标

| SLI | 公式 | 目标 | 告警与发布影响 |
|---|---|---:|---|
| 真实任务完成率 | canonical completed / canonical attempts | >= 90% | 单窗口低于目标为警告；连续两窗口低于目标阻断 Phase 1 退出 |
| 确定性正确率 | 通过确定性 grader 的 completed / 可评分 completed | >= 90% | 同完成率；不得用 LLM Judge 覆盖确定性失败 |
| Run P95 延迟 | canonical Run duration 的 P95 | <= 10 s | 超过 8 s 提示，超过 10 s 警告；不单独阻断安全修复 |
| 控制生效率 | 已确认 cancel/steer / 合法控制请求 | 100% | 任一失效为警告；导致越权或不可停止为阻断 |
| 恢复成功率 | 故障注入后安全到达终态 / 恢复尝试 | 100% | 任一失败阻断阶段退出 |
| 重复副作用 | 同一幂等键发生的重复外部副作用数 | 0 | 任一实例立即阻断 |
| 预算越界率 | 越过已持久化 Token/费用/时间上限的 Run / 受限 Run | 0 | 任一实例阻断 |
| Trace 关联完整率 | 可由 run_id 关联 Event 与根 Span 的 Run / 被采样 Run | 100% | 低于 99% 警告；无法定位安全故障时阻断 |
| OTLP 敏感内容泄漏 | 未授权 Prompt/Secret/正文出现在导出信号的次数 | 0 | 任一实例立即阻断 |
| Exporter 影响运行 | 因观测导出失败而失败或重复执行的 Run 数 | 0 | 任一实例立即阻断 |

10 秒 Run P95 目标来自 Phase 0B DeepSeek 30 任务基线 P95 7.37 秒，并保留约 35% 的运行波动余量；
90% 完成/正确率目标低于该基线的 completed 30/30 和原始规则 28/30，避免用历史最佳值伪造保证。
1.11 必须用冻结后的 Phase 1 Dataset 重新验证，不能沿用 Phase 0B 数字宣布达标。

## 定位与处理手册

1. 从 Eval Attempt 的 `run_id` 打开 AgentEvent 时间线，确认终态、预算、审批、重试与 artifact 事实。
2. 在 Web Trace 时间线按同一 Conversation/trace 查看 Run、Turn、Context、Model、Policy、Approval、
   Tool、Sandbox、Storage Span；用 P50/P95 判断是单点异常还是窗口退化。
3. Provider/Tool 失败按安全错误类型、route、tool 名和事件 sequence 最小复现；不复制 Prompt、Secret、
   工具正文或完整错误到 Metric label 和审计日志。
4. 投影或 exporter 故障先重建投影/重放同一事件，再比较 OTLP 接收结果；不得重跑已经成功的副作用。
5. 安全、重复副作用、预算越界和不可停止问题设为“阻断”；普通延迟单窗口退化为“警告”；容量接近
   阈值或一次 exporter 丢弃为“提示”。例外必须记录负责人、原因、到期时间和恢复条件。

Phase 4 才把这些告警接入自动发布门禁；Phase 1.11 使用同一阈值给出人工、可复现的阶段退出结论。
