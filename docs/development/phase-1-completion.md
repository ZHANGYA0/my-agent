# Phase 1 完成记录

完成日期：2026-09-01

## 上下文与压缩

- `HeuristicTokenEstimator` 统一估算指令、工具 Schema 和对话项 Token。
- 压缩阈值和保留最近项数可通过环境配置。
- Runtime 在模型轮次前自动触发压缩；失败时保留完整上下文并写入失败事件。
- `context.compacted` 保存输入项范围、触发阈值、压缩前后估算、压缩器与模型、Prompt 版本、
  结构化摘要、替换项和验证结果。
- Reducer 应用压缩事件，因此进程重启后的模型上下文与压缩后上下文一致。
- 建立压缩回归集和事实保留率、指令保留率指标；当前固定回归集两项指标均为 100%。

## Provider 可靠性

- `ModelGateway` 统一提供最大尝试次数、指数退避、单次超时和每分钟客户端限流。
- 错误被分类为限流、超时、临时、认证、非法请求和致命错误。
- 只重试可恢复错误；`model.failed` 记录分类、可重试性和实际尝试次数。

## 工具可靠性

- 注册时校验工具 JSON Schema 自身是否合法。
- 策略判断和工具执行前均校验调用参数，非法参数形成可回填给模型的 `tool.failed`。
- 每次工具调用使用稳定的 `<run_id>:<call_id>` 幂等键，并传入可信执行上下文。
- 恢复时，支持幂等的副作用工具可使用原键安全重试；不支持幂等的工具会阻止重复执行并返回
  `duplicate_execution_suppressed`，由模型或人工处理不确定结果。
- 增加 HTTP 和 CLI `recover` 入口，能够继续非终态持久化 run。

## 数据库

- 使用内置 Alembic revision 管理 schema，不再依赖应用层 `create_all`。
- 旧 Phase 0 数据库可被识别并登记为初始 revision，不重复建表。
- PostgreSQL 对同一 run 使用事务级 advisory lock，原子分配 sequence；唯一约束冲突统一转为
  `ConcurrencyError`。

## 验证结果

- 20 项测试通过。
- Ruff 检查通过。
- Pyright strict 检查通过。
- 新增专项覆盖：压缩事件与重放、压缩回归指标、Provider 重试与错误分类、工具参数拦截、
  副作用恢复防重、Alembic revision。

## 下一阶段边界

Phase 2 将实现强 Sandbox backend 和可治理的长期记忆。当前 `LocalProcessSandbox` 仍不是容器或
微虚拟机安全边界。
