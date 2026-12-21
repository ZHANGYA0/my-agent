# 重复调用提示与受管理等待：实现记录

日期：2026-11-15。对应方案：`repetition-and-wait-plan-2026-11-15.md`。

## 文档分支核验

本次先成功执行远程读取和 `fetch`，重新验证了 Git 写入及网络能力。
远程 `docs/repetition-and-wait-plan` 已包含 `a96f54a`，父提交为原方案 `59b4b67`。
指定文档的本地及远程 Git blob 均为 `64b8aa8725fb376e3f7f810896c8db5b9f310245`。
因此没有制造重复提交；明确推送该远程跟踪引用到目标分支，返回 `Everything up-to-date`。

保留当前工作分支及其他未提交内容，没有整体暂存、重置、覆盖工作区或切换工作树。
运行时实现留在当前工作区，没有混入文档分支；暂存区为空。

## 已实现

### 重复观察及总结

- 新建 `runtime/repetition.py`，从持久化的模型完成、工具启动及真实结果事件重建连续轮次。
  签名包含工具名及完整规范化 JSON 参数；同轮重复调用贡献一轮，执行结果仍逐个保留。
- 默认第 3、6 轮真实执行后生成 `runtime.repetition_hint`。提示使用独立系统输入项，
  只包含可信固定文案、运行及证据标识、哈希、计数和结果相等事实。
  工具参数、输出及错误正文不会提升为系统指令；原始结果不变。
- 只有携带提示的模型请求产生持久化完成响应后，才记录为送达；失败、重试及提示事件本身
  不新增工具轮次或提示送达次数。预算提前交还的证据也分别记录生成及实际送达的提示。
- 第二次提示送达后继续请求相同签名，先持久化 `run.summary_requested`，整批工具不启动。
  未执行调用逐个保留并补齐 `execution_status=not_executed` / `error_code=summary_only`。
- reducer 恢复 `execution_phase=summary_only`，分发层另有执行保护。
  总结请求移除工具定义并使用 `tool_choice=none`；模型仍请求工具时同样不执行。
  两次总结模型尝试的上限可恢复；已有有效总结答复落盘后崩溃，恢复直接完成交还。
- 轮次、时间、Token、费用均参与总结预留与请求前的硬预算检查，
  不依赖 `terminal_synthesis_enabled` 开关，也不在硬预算耗尽后额外请求模型。
- 完成事件、RunState、会话投影、API、运行观测及评测增加交还语义。
  `completion=handoff` 与 `handoff_reason` 保留原因，评测单独统计 `handoffs`，
  即使输出恰好匹配期望，也不自动判为任务验收成功。
- 新策略及阈值写入 Run 预算快照。旧快照缺少策略版本时保留 legacy 行为；
  兼容旧阈值配置输入，新旧配置冲突时报错。事件版本升至 23。
- 动态系统输入在上下文容量检查之前加入；不写入持久对话正文或参与工具结果指纹。
  新 Run 不投影旧 Run 的动态指令。OpenAI、Compatible、Anthropic 的请求结构均有验证。

### 受管理任务及等待

- `tools/managed_terminal.py` 提供 `terminal_start`、`terminal_wait` 和组合工厂
  `managed_terminal_tools`，已接入 `scripts/run_terminal_bench_agent.py`。
- `terminal_start` 沿用命令执行的 R2 审批边界，使用持久调用身份确定 `job_id`。
  已占用身份不重新启动；即使启动登记过程中中断，也不能用新身份自动重放副作用。
- 自包含 Linux worker 仅通过注入的隔离终端端口执行。监督进程记录 PID、启动身份、
  boot ID、日志身份、启动时间，并在真正 `wait()` 后原子写入退出码。
  不根据 PID 消失、日志静默或超时推断任务成功或存活。
- `terminal_wait` 使用当前 Run 的登记范围，记录真实输出、退出状态、等待耗时及可重放 cursor。
  cursor 绑定日志设备、inode、偏移和前缀指纹，轮转、截断或重写均明确返回未知。
  分块 UTF-8 日志及退出前最后输出有保留测试。
- 每次等待最多 590 秒，工具仍保留 600 秒上限。首次启动时持久化绝对等待截止时间，
  受 Run 截止时间约束；恢复只使用原剩余时间。传输卡住也不能延长观察窗口。
- 等待取消停止观察，不终止后台任务；新适配器仍可继续读取同一任务的可靠日志及退出记录。
- 等待声明 `expected_wait`；仅可靠确认存活的超时等待免于普通重复观察。
  已退出、未知或不可用的重复查询仍可提示和交还；summary_only 不允许继续等待。
- 正则输入最多 256 字符，计算最多 50ms，跨读取边界保留 4096 字节匹配窗口。
  同时保留匹配与已知退出事实；模式计算超限也不吞掉已读取的日志。

## 验证

主回归：204 passed，1 skipped。唯一跳过项需要真实 PostgreSQL URL；
内存及 SQLite 事件存储、API 和事件协议检查已执行。

最终补充的重复观察专测：31 passed，包含新增的第二条提示请求中断恢复、
部分并行结果恢复，以及预算交还提示证据校验。与主回归合计覆盖 206 个不同测试用例。

主要测试入口：

- `tests/unit/test_repetition_observation.py`
- `tests/unit/test_managed_terminal.py`
- `tests/unit/test_run_budgets.py`
- `tests/unit/test_conversation_runtime.py`
- `tests/unit/test_context_management_v2.py`
- `tests/unit/test_terminal_bench_runtime_bridge.py`
- OpenAI、Anthropic、DeepSeek Provider 单测
- `tests/unit/test_eval_repository.py`、`tests/unit/test_phase1_observability.py`
- `tests/unit/test_event_invariants.py`、`tests/contract/test_event_store.py`
- `tests/integration/test_api.py`、`tests/integration/test_product_api.py`
- `tests/evals/test_phase1_client_protocol_suite.py`

真实 Linux 进程测试通过本机 WSL 的 Ubuntu 执行：覆盖后台启动、可靠退出码、最后日志、
同身份不重复启动、跨 Run 拒绝、正常超时、跨观察匹配、取消后继续观察和适配器重建。
另有进程身份缺失或复用、日志轮转/截断/重写、UTF-8 分块及传输截止时间的确定性测试。

修改范围的 Ruff 检查及 Pyright 严格检查通过。没有执行付费真实模型效果评测。

## 适用范围

受管理后台适配器要求被分配环境具有 Linux、Python 3、bash 和可查询的 `/proc`。
登记文件位于该环境的 `/tmp/my-agent-managed`，按 Run 隔离；环境或登记丢失时返回未知或不可用。
它不为现有普通主机命令工具自动增加后台执行能力，也不提供跨 Run 的任务访问授权。
跨块正则保证受 4096 字节重叠窗口约束，不承诺无限长匹配跨度。

本次保留一般硬预算耗尽的失败语义，没有推广其他预算结束原因的可选终局作答。
