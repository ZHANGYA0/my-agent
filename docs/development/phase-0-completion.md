# Phase 0 完成记录

完成日期：2026-09-01

## 交付范围

- 自研多轮 Agent Loop，支持最大轮数停止和空响应失败。
- 统一模型、工具、策略、Sandbox、事件存储协议，核心层不依赖厂商 SDK 类型。
- Append-only 事件、Reducer 重放、暂停、人工批准/拒绝和恢复入口。
- Demo、OpenAI Responses 和 DeepSeek Provider adapter。
- 内存、SQLite 和 PostgreSQL EventStore adapter，以及 expected sequence 并发检查。
- CLI、HTTP、NDJSON 流式事件接口。
- Echo、工作区文本读写和受限命令工具。
- 本地进程 Sandbox 的工作区、环境、超时和输出边界。
- OpenAI Agents SDK 配对评测对照组骨架。

## 完成证据

- Phase 0 原有 13 项自动测试全部通过。
- 架构测试确认 OpenAI、FastAPI、SQLAlchemy 等框架没有渗入核心模块。
- 单元测试覆盖工具循环、审批恢复、拒绝回填、路径边界和 Provider 格式转换。
- 契约与集成测试覆盖事件顺序、乐观并发、SQLite 持久化和 HTTP 完整闭环。

## 移交到 Phase 1 的已知边界

- 压缩器有公开 Prompt 和结构化输出，但尚未自动触发或写入压缩事件。
- Provider 没有统一重试、退避、限流、超时和错误分类。
- 工具公开 JSON Schema，但执行前没有统一运行时校验。
- 副作用调用缺少稳定幂等键，工具开始后崩溃可能导致恢复重放。
- 数据库通过 `create_all` 建表，PostgreSQL 同 run 追加缺少事务锁。

以上边界均已在 Phase 1 中处理。
