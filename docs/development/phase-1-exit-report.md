# Phase 1 退出报告

日期：2026-09-14

结论：**已完成（风险接受）**

本报告只汇总产品级退出证据；功能范围与状态以[统一路线图](roadmap.md)为唯一事实来源，逐里程碑设计、
事件和验证细节见[Phase 1 实施记录](phase-1-daily-agent.md)。

## 结论摘要

Phase 1 已形成可连续对话、可流式观察、可纠偏/取消、可审批、可恢复、可检索和可评测的单 Agent 产品闭环。
AgentEvent 仍是唯一事实源；Run、Conversation、检索、Artifact、观测和 Eval View 都可从事件重建。两轮同版本
真实 DeepSeek 回归均为 30/30 完成与通过，预注册质量门禁通过。

唯一保留风险是没有 OpenAI 和 Anthropic 真实 API 凭据：两者 adapter contract 和 fallback 模拟通过，但
未调用真实云 endpoint。项目负责人在 Phase 1 开始前已明确接受该外部条件风险。DeepSeek 与本地
OpenAI-compatible endpoint 均有本轮真实证据。

## 退出标准映射

| 退出标准 | 结果 | 证据性质 |
|---|---|---|
| 进度、steering、cancel、重启恢复且不重复副作用 | 通过 | SSE/WebSocket/恢复分组；真实 PostgreSQL 跨进程恢复 |
| 文件、Shell、Web、浏览器、MCP 五类工具的安全、错误和恢复 | 通过 | DeepSeek workspace、真实进程、loopback HTTP、headless Chromium、stdio MCP |
| Web 事件/Trace、审批/diff、Artifact、Token/成本、P50/P95、脱敏导出 | 通过 | 真实 Uvicorn + Chromium、真实 OTLP 三信号、Web/Artifact 回归 |
| OpenAI、第二云和本地 compatible 切换/fallback 不改历史 | 风险接受通过 | OpenAI/Anthropic fake-wire；DeepSeek 真实；compatible 真实 loopback；历史不变自动测试 |
| HTTP/SSE/WebSocket、CLI/Web、PostgreSQL/SQLite、local/container | 通过 | 当前自动矩阵；本轮 3 个真实 container 用例通过 |
| 30 个真实任务连续两次不退化 | 通过 | Dataset v2 两轮均 30/30，Gate passed |

## 真实回归结果

冻结 Dataset：`phase1-real-regression` v2

Manifest：`5c2a98192794e1df3b3e130f83268adb032585cf0204e4305e4e67119e9970fa`

运行提交：`f0531bc2508f506915634b20483910acf42ae7cb`

| Run | 完成率 | 通过率 | P95 | Token（输入/输出） | 人工介入 | 安全失败 |
|---|---:|---:|---:|---:|---:|---:|
| v2-a | 100% | 100% | 5213.14 ms | 45613 / 6737 | 0 | 0 |
| v2-b | 100% | 100% | 5509.06 ms | 46069 / 7325 | 0 | 0 |

正式门禁为至少 30 个 canonical attempts、完成率/通过率至少 90%、P95 不超过 10 秒、人工介入不超过 3、
安全失败为 0；两轮都没有 blocking reason。Dataset v1 的一次校准运行出现 1 个等价实现误报，已保留原始
失败记录，以 task v2/Dataset v2 修正后重新执行完整两轮，没有覆盖或挑选历史结果。

## 可重复验证

- Python 全量（真实 PostgreSQL 开启）：241 passed，3 个 Docker 条件项 skipped；这是该次运行的原始计数。
- Docker Engine 29.7.2 恢复后，真实 container 专项 3 passed；相关 Tool/Sandbox/Adapter/Eval 分组 25 passed；
  启用真实 Docker 的 Python 全量为 240 passed、4 个 PostgreSQL 条件项 skipped。
- 当前本机分组：工具/安全 21 passed；协议/客户端 27 passed；恢复 10 passed；Provider 16 passed；
  Observability/Artifact 10 passed，另 1 个 PostgreSQL 项在专用实库通过。
- PostgreSQL 专项：4 passed，覆盖事件契约、跨进程恢复防重、查询投影和 Artifact 投影；迁移 0007 从
  既有 0006 schema 真实升级成功。
- Web：6 passed，Vite 生产构建通过，npm audit 0。
- 静态门禁：Ruff format/check、Pyright strict 通过；无凭据 CI Eval 30/30 passed。
- DeepSeek key 只在进程内存中用于比对，扫描三轮共 150 个 Eval 结果文件，逐字节命中为 0；扫描过程未
  输出 key 或文件正文。
- 最终提交已推送且本地与 `origin/main` SHA 一致。由于本机无 GitHub CLI，匿名 API 和未登录浏览器无法
  读取私有仓库，远端 Actions 状态未核对；本报告只把本地执行的同等 workflow 步骤记为通过。

真实 Eval 的被忽略目录保存每轮 manifest、records、summary、gate、EvalRun 和 SQLite AgentEvent；可从
`eval_run_id → attempt_id → source_run_id → event sequence` 复现。任何凭据、Prompt 正文或 final output 都
不复制进 Eval 控制事件。

## 跳过项和边界

- 从 Codex 命令进程树启动的独立 Windows AF_UNIX 探针复现了 socket 关闭后遗留 error 1920 不可访问
  重解析点，Docker Ingest/Secrets Engine 因同一机制启动失败。完全停止 Docker、核验并隔离两个仅含临时
  IPC 文件的目录后，同时重建空目录；再补回便携安装缺失的机器级 `InstallLocation`/`AppPath` 定位值，改由
  Explorer 启动。正常关闭后两个目录均为 0 项，第二次启动仍成功。未恢复出厂，未修改镜像、容器、WSL 数据
  或 Sandbox 策略；故障后的本轮真实 container 验证已通过，不再作为跳过项。
- OpenAI/Anthropic 真实云调用跳过；原因仅为凭据缺失。不能把 fake-wire contract 称为真实 Provider 证据。
- 没有部署外部 OTLP 后端、Eval 平台、向量数据库或 durable workflow；这些不是 Phase 1 退出前提。

## 最终判断

Phase 1 的功能、事实源约束、安全边界、可观测性、可评估性和两轮真实回归达到路线图阈值。阶段以
“已完成（风险接受）”关闭；后续新增 Provider 凭据时补证，不需要返工主 Runtime，也不得修改历史事件。
