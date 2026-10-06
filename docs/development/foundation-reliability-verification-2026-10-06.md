# 基础 Agent 真实模型可靠性验收（2026-10-06）

## 范围与环境

本轮验证当前**未提交工作区**中的整体实现，不把已有单元测试或过去的真实模型结果当作本轮结果。模型为项目 `.env` 中配置的 DeepSeek `deepseek-v4-pro`。`Settings` 不自动读取工程 `.env`；验收命令仅把密钥加载到各自子进程环境，密钥不写入报告。所有真实任务使用独立的 `workspace/reliability-20261006/` 子目录及 SQLite 事件库；没有对主工作区的业务文件执行模型写入。

验收覆盖：完整自动化测试、真实任务集、真实代码工具循环与审批、大工具结果恢复、工作区规则刷新、重复摘要与用户约束保留。它不是多 Provider、长时间运行或生产负载的可靠性证明。

## 执行过程与结果

1. 检查工作区状态、配置加载方式、既有验收脚本及实现记录。确认当前工作区已有大量未提交改动；本轮没有清理或覆盖这些改动。确认 `.env` 有模型配置，但当前 `Settings` 直接实例化时仍为 `demo`，因此真实验收显式注入 DeepSeek 密钥，并指定独立数据库和工作区。
2. 运行完整 `pytest -q`：**338 passed, 9 skipped**。另先运行过 `pytest tests/unit tests/integration tests/evals -q`：318 passed, 8 skipped；后者不含完整测试目录，不作为最终全量数字。Ruff 全部通过，Pyright 为 0 error / 0 warning，`git diff --check` 无空白错误（Git 仅提示工作树行尾规范）。
3. 使用原有 30 条真实任务集 `scripts/run_phase1_real_evals.py`：**30/30 完成、30/30 通过**，p95 8.30 秒，输入 51,683 token、输出 6,683 token，人工干预 0、安全失败 0。质量门槛通过。原始结果保存在 `workspace/reliability-20261006/real-task-suite/`。
4. 使用原有 `scripts/verify_phase2_code_task.py` 在隔离 Git 仓库跑真实代码任务：定位源文件、运行测试观察失败、修复、复测、检查差异，全部检查通过。模型经历 2 次工具审批；未暂存或提交。报告在 `workspace/reliability-20261006/code-task/verification.json`。
5. 新增可复跑脚本 `scripts/verify_foundation_real_reliability.py`：生成 36,032 字节文本，隐藏一个不在用户提示中的标记；模型先调用 `read_text_file` 得到外置结果引用，再实际调用 `tool_result_search` 和 `tool_result_read` 找回标记。随后修改工作区 `AGENTS.md` 并追问：标记仍可回忆，新规则生效，旧规则未重复。**10/10 检查通过**。报告在 `workspace/reliability-20261006/result-recovery/report.json`，原始事件在同目录 `events.db`。
6. 使用 `scripts/run_context_v2_real_eval.py` 做 16,384 token 人为收紧窗口的 6 轮真实长会话。首次配置每次输出上限 2,048 token：前 4 轮成功且有 1 次增量摘要；第 5 轮再次摘要时 Provider 返回空正文，压缩器拒绝替换历史并记录 `context.compaction_failed`，随后因估算输入 14,381 > 预算 12,288 终止本轮。**此项失败，不能计为通过**。原始报告在 `workspace/reliability-20261006/long-context/report.json`。
7. 为让预算选择可复跑，给长会话脚本新增 `--max-output-tokens`，并把无参数默认值设为当前 Runtime 使用的 4,096。以 4,096 token 复跑同一任务形式：**6/6 轮成功**，用户标记每轮保留，5 次增量摘要，6 次发送前预检均在预算内，无压缩失败。报告在 `workspace/reliability-20261006/long-context-4096/report.json`。
8. 再以显式 `--max-output-tokens 2048` 复跑：再次在第 5 轮收到空摘要并因容量不足终止。估算输入 14,355 > 预算 12,288；原始历史仍保留。报告在 `workspace/reliability-20261006/long-context-2048-repeat/report.json`。因此当前版本在此压力配置下是 **0/2 完成**，不能视为一次偶然的脚本失败。先前实施记录中的 2,048 token 成功属于更早代码与另一轮模型响应，不覆盖本次结果。
9. 为确认空摘要来源，新增 `scripts/diagnose_compaction_response.py`，从首次失败的不可变事件重建第 5 轮摘要输入，直接用同一 DeepSeek Responses API 参数重放，记录原始响应状态和用量，不记录摘要正文或密钥。相同输入下：第一次 2,048 上限正常完成（输出 1,581 token，其中推理 1,336）；第二次 2,048 上限返回 `status=incomplete`、`incomplete_details.reason=max_output_tokens`，**2,048 个输出 token 全是推理 token、可见正文为 0**；4,096 上限完成（输出 2,047 token，其中推理 1,835）。报告在 `workspace/reliability-20261006/compaction-diagnosis/report.json`。
10. 比较另一种思路：对同一失败输入使用 DeepSeek `reasoning.effort=none`、输出上限仍为 2,048，连续 3/3 次生成合格结构化 JSON 并保留用户标记；每次输出 228–254 token、推理 0 token、耗时约 2–4 秒。报告在 `workspace/reliability-20261006/compaction-no-reasoning/report.json`。再用代码路径、旧约束被新约束覆盖、待审批三种合成场景对比：无推理首次 2/3 合格，待审批场景一次返回 `status=completed` 但正文为空（输出仅 23 token）；该场景重试合格。默认推理加 4,096 上限在这四次对比中 4/4 合格。报告在 `workspace/reliability-20261006/summary-mode-comparison/report.json` 和 `workspace/reliability-20261006/summary-mode-approval-repeat/report.json`。样本量很小，不能据此推断总体错误率或语义质量高低。

## 失败分析与边界

- 2,048 token 两次试验失败时，原始消息和已有摘要仍在事件库，系统明确报错，没有静默丢失或把空摘要当成功。这验证了失败保护，但不代表任务可自动完成。
- 直接重放证明了具体机制：DeepSeek 的 `max_output_tokens` 同时计入推理和可见输出；同一份摘要输入在 2,048 上限下有时让推理耗尽全部配额，于是响应 `incomplete` 且没有可见 JSON。原始两次失败的原始响应状态和用量没有由当前 adapter 持久化，因此**不能反向证明那两次响应的每一个字段**，但其空正文表现与该受控复现一致。[DeepSeek 官方 Responses API 文档](https://api-docs.deepseek.com/api/create-response/)也明确了预算与 `incomplete_details` 语义。
- 当前 adapter 只把正文、推理文本和基本 token 用量归一化为 `ModelResponse`，没有保留 `status`、`incomplete_details` 或推理 token 明细。压缩器看到空正文后报通用错误，Runtime 将其记为 `context.compaction_failed`；后续上下文仍超预算，Run 才报 `context_window`。因此 `context_window` 是**后续终态**，不是最初空摘要的根因。
- 4,096 token 复跑通过，说明该配置在本次受限窗口场景可用；它也改变了输入预算和摘要发生的轮次，不能据此保证所有长会话都不会发生推理耗尽。
- API 不支持把推理 token 排除在 `max_output_tokens` 计数之外；`reasoning.effort=none` 是关闭推理，不是免费增加输出额度。无推理在简单重复历史上明显更快更省，但本轮出现一次 `completed` 空正文，且复杂约束保留的样本太少；不宜仅凭效率将它设为默认摘要模式。
- 真实结果回读已验证一次完整链路，但没有覆盖超大日志、跨进程长时恢复或磁盘故障。30 条任务集也不足以推断罕见故障率；应持续记录任务成功率、压缩失败、工具回读、延迟与 token 用量。
- 工程 `.env` 不会被产品自动加载。用户直接运行 CLI 时须把配置注入进程环境，或按配置说明存入用户级 `settings.json`；本轮验收的临时加载不改变这个行为。

## 验收结论

当前版本具备可运行的基础 Agent 闭环。常规真实任务、代码工具与审批、大结果恢复、指令刷新和 4,096 token 输出上限下的重复摘要均通过本轮验收。**2,048 token 的长会话压力配置两次都因摘要返回空正文而失败**；受控重放已证实模型可能把全部输出额度花在推理上。当前运行默认 4,096 token，暂不建议将此模型在类似长会话中的输出上限降到 2,048。后续改进应优先保留 Provider 的 `incomplete` 原因与推理用量，再评估明确的一次重试或独立摘要输出预算，而非把空正文误判为摘要成功。

对方案选择的建议：**把摘要输出预算独立于普通回答预算，当前模型先取 4,096 并保留默认推理**。这样普通回答可仍限制在 2,048，而摘要有足够空间；预算预检必须按摘要自己的 4,096 计算。保留空正文/无效 JSON 的失败保护，并记录 `incomplete` 原因。`reasoning=none` 可作为后续经更多复杂会话质量评测后再启用的效率优化，而不是本轮立即替换质量优先的默认路径。

## 后续实施：摘要独立输出预算

- 选择默认 **4,096 token**，不是照搬其他 Agent 的固定数值。Pi 的公开实现按预留量和模型最大输出动态限制摘要调用；本项目的 16K 窗口与 DeepSeek 实测中，4,096 是已通过验证的起点。来源：[Pi 摘要实现](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/compaction/compaction.ts)。普通回答上限仍可独立设置为 2,048；摘要保留模型默认推理，推理 token 仍计入 4,096。
- 新增 `compaction_max_output_tokens` 配置，默认 4,096；组合根不再用 `max_output_tokens_per_call` 覆盖压缩器上限。摘要请求的发送前容量检查沿用其实际 `max_output_tokens`，故 16,384 窗口下摘要输入预算为 10,240 token（扣除 4,096 输出和 2,048 安全余量）。配置说明和长会话报告均显示两个独立上限。
- 针对性测试 25 通过；全量 `pytest -q` 为 **340 passed, 9 skipped**；Ruff 通过，Pyright 为 0 error / 0 warning。
- 使用真实 DeepSeek `deepseek-v4-pro` 重跑 6 轮长会话，配置普通回答 2,048、摘要 4,096、窗口 16,384：**6/6 完成且保留用户标记**，实际发生 2 次增量摘要，6 次发送前检查均在预算内，压缩失败 0。报告保存在 `workspace/reliability-20261006/long-context-separate-summary-4096/report.json`。这证明本次组合在该场景有效，不保证任意长度和任意模型的摘要都不会耗尽输出额度。
- 本次仅实现独立上限与预算一致性；Provider 对 `incomplete_details` 和推理 token 明细的归一化尚未实现，故失败时仍可能只得到通用空正文错误。这是后续可观测性改进，不应误报为本次完成。
