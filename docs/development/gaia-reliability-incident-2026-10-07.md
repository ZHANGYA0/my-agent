# GAIA 本地评测可靠性事件记录（2026-10-07）

本记录按时间顺序保留失败现场、修复与多轮复验；**最终状态见文末**，中途的“进行中/待补”描述是当时状态。它不是 GAIA 官方榜单成绩。题目和标准答案属于受限数据，保留在本机 Git 忽略目录，不复制进本文档。

## 现场与复核入口

- 原始运行目录：`D:\my-agent\workspace\public-benchmarks\gaia\20261007T140836Z`。后续运行不得覆盖。
- `manifest.json` SHA-256：`29F961B8055D45AC6773425B6C9A465C23E5DD1E70CCC020246E44EDC635E767`。
- `results.json` SHA-256：`49EA82B4A0FD32CAF70AA44E7EE029EDF75565C3559372E4A958D9122313D0DF`。
- 每题 `cases/<task_id>/events.db` 是完整事件事实源。可用 `Get-FileHash <path> -Algorithm SHA256` 检查原件。
- 可直接执行只读核验脚本：`.venv\Scripts\python.exe scripts\inspect_gaia_reliability.py workspace\public-benchmarks\gaia\20261007T140836Z --task-id 0383a3ee-47a7-41a4-b493-519bdefe0488`。它输出文件哈希、状态计数、相关事件和压缩来源内的工具 call_id；不输出题目与标准答案。已在原始事件库上执行，输出中的 #608、#609 与下文一致。
- 去掉 `--task-id` 则汇总全轮失败类型。已对基线执行，重算得到 `context_window=12`、缺失流完成事件 4、`turns=6`、`wall_time_seconds=1`，且失败题中压缩失败事件 12 条；与原始报告及本记录吻合。
- 运行条件见 manifest：官方 validation Level 1 无附件 42 题，`deepseek-v4-pro`，每题最多 12 轮/300 秒，公共网络读取开放、HTTPS 网页读取逐次由评测器审核批准。评测器未自动批准命令、下载或 HTTP 读取。

## 问题现象

42 题中 8 正确、1 完成但错误、23 运行失败、10 因审批暂停；无评测器异常。23 个失败中，12 个报 `context_window`，6 个报 `turns`，4 个报 `RuntimeError: Didn't receive a response.completed event`，1 个报单题时间耗尽。12 个上下文失败均能在对应事件库中找到先发生的 `context.compaction_failed`：6 个 `No tool output found for tool call`（供应商 HTTP 400）、3 个摘要模型无文本、3 个摘要 JSON 解析错误。因此 `context_window` 是压缩失败后的终态，并非证据表明实际达到模型物理窗口。

复核用的原始样本（事件序号为该题事件流中的 sequence）：

| task_id | 现场事件 | 证据库 SHA-256 |
| --- | --- | --- |
| `0383a3ee-47a7-41a4-b493-519bdefe0488` | #608 `context.compaction_failed`，来源 items `[1:28]`，400 缺少 `call_00_6l1rJizT7dQDlYUXRgMc1652` 的工具输出 | `0121E222DEA55BE066E15D8B185C1AB2C96864F760DDEC41FA604019F057178D` |
| `23dd907f-1261-4488-b21c-e9185af91d5e` | #474 `context.compaction_failed`，摘要模型未返回文本 | `5CD43FC1F0F57388391808EF7C7898752860F42A0ABAFC4FE20909E97ECA73FF` |
| `3f57289b-8c60-48be-bd80-01f8099ca449` | #926 `context.compaction_failed`，`JSONDecodeError` | `E295253858724603FE88FF299C07C0BAAD6AA0D05C09B5CEA7D1C14F4DC3229B` |
| `3cef3a44-215e-4aed-8e3b-b1e3f08063b7` | #4102 `run.failed`，缺少 `response.completed` 终止事件 | `E17095550FE57E5659F461510576B77528AF431F96DBFFB67E71243CDAD4AE23` |

第一题还可从 #1–607 的事件重建压缩前 `RunState`：items `[1:28]` 最后一项是 `call_00_6l1rJizT7dQDlYUXRgMc1652` 的 `tool_call`，匹配的 `tool_result` 留在范围外。原算法按 item 数量切前缀，只检查了紧邻边界的一种工具调用/结果组合，未处理并行工具调用跨边界。DeepSeek 的 Responses API 要求每个 `function_call` 都有匹配的 `function_call_output`，故这个 400 有可重建的因果链。

## 根因与边界

1. **已证实：上下文预算使用了通用默认 16,384，而不是所选模型的窗口。** 原配置 `Settings.model_context_window_tokens=16384`，DeepSeek adapter 无模型限额表；本机已授权的 DeepSeek `/models` 返回 `deepseek-v4-pro` 的 `context_window=1048576`、`max_output_tokens=393216`。[官方模型文档](https://api-docs.deepseek.com/quick_start/pricing/)也列为 1M 上下文、最大 384K 输出。用户指定的每轮输出预算与模型物理最大值须分开。
2. **已证实：摘要请求可以携带孤立的工具调用。** 上述事件重建给出确切 call_id；[DeepSeek Responses API](https://api-docs.deepseek.com/api/create-response/)规定 `function_call` 必须有匹配的 `function_call_output`，这解释 6 个 400。
3. **已观察、机制待验证：摘要无文本或 JSON 不合法。** 当前摘要默认最多 4,096 输出 token，DeepSeek 默认思考模式，输出额度包含思考 token；这可以造成无可见正文，但不能仅由现有日志断言 3 次都由额度耗尽导致。代码目前无定向重试。
4. **已观察、机制待验证：4 次流式响应缺少 `response.completed`。** 现有 adapter 对该事件直接抛异常。需区分供应商 `response.incomplete`、`response.failed` 或传输中断，不可把部分流式内容假装成完整回答。
5. `turns`、时间耗尽及答案错误不等同于压缩代码缺陷；10 次审批暂停是刻意保留的权限边界，不应为了分数自动放行高风险动作。

## 修复与复测记录

已做的代码调整：

1. DeepSeek 已知模型的窗口与物理最大输出放到 adapter 附近的模型表；`deepseek-v4-pro` 默认运行输入窗口改为 1,048,576，普通单轮输出预留 8,192，摘要输出预留 8,192，摘要使用 `minimal` 思考。显式配置仍可覆盖，未知模型沿用通用值。
2. 压缩时，工具调用、工具结果、推理项会转成带来源标记的普通历史文本，模型摘要请求不再发送 `function_call`/`function_call_output` 协议项。掩码之后重新估算真实摘要请求的 token。
3. 对 Run 内压缩，按 `call_id` 检查截断边界，确保并行调用与相应结果不分处摘要替换边界两侧；旧事件内容不改写。

初次两题短试跑在 `20261007-gaia-retest-v1/`。第 1 题由基线的 `context_window` 失败变为 12 轮耗尽，第 2 题完成且正确。这轮在两题后**主动中止**，原因是复核时发现仅修正摘要传输形状，还需修正摘要替换后的主对话边界。目录作为中间现场保留，不计完整子集成绩。

第二轮复测目录：`D:\my-agent\workspace\public-benchmarks\gaia\20261007-gaia-retest-v2`。启动参数：`--level 1 --without-attachments --limit 42 --max-turns 12 --max-seconds 300 --network-domain '*' --approve-web-reads`，数据根目录与 metadata 与基线相同，`uv run --env-file .env --no-sync` 仅把本机凭据注入子进程，不写入报告。该轮在 **17 题**后主动中止，以修复下面的流式终态问题；它是保留的中间现场，**不是完整子集成绩**。

复测启动时关键文件 SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| `src/my_agent/context/compactor.py` | `79520FDED99B7CE7781B005646E7B57512CF07EEE3600D7B2CA73C35247E7D63` |
| `src/my_agent/runtime/loop.py` | `61A891980C6AF1D76EB171425CD1C62EEA60A9A68C94C3AA41A29151C31C9D2B` |
| `src/my_agent/composition/bootstrap.py` | `B9FA3EBDD4FFBFCAE7C502C4B6D5AB6A524BC8CF283C08C1122142B4113FEB04` |
| `src/my_agent/models/providers/deepseek.py` | `C77184774782959E869B21CF8F34550DEC423B3DA42C54E7431C8BF618718F49` |
| `scripts/run_gaia_eval.py` | `4FD2533073D2D0A8FA89E697924C4F4D22B65EFD4577E00673438FC7BB3E14F0` |
| `src/my_agent/evals/gaia.py` | `6A049A6B6A6E46A50C0FA7F4B245E812F7BAA767904EB20216DC4734976D29CC` |

修复后专项测试 16 通过；全量后端回归 **350 通过、9 跳过**（81.74 秒）；Ruff、Pyright、`uv lock --check`、`git diff --check` 均通过。真实题结果待补。

另对修复后的摘要器做了一次真实 DeepSeek API 烟测：输入仅含合成标记 `ORCHID-741` 和没有结果的 `orphan-test` 工具调用；返回 `json_parsed=true`、`schema_valid=true`、标记保留，未出现原来的缺失工具输出 400。首次诊断命令误读未设置的 `DEEPSEEK_API_KEY`，在本地即抛 `KeyError`，**没有发起 API 请求**；改为本项目实际使用的 `MY_AGENT_DEEPSEEK_API_KEY` 后成功。该小烟测不替代真实 GAIA 子集复测。

复测中发现的残余问题：第 15 题 `50ec8903-b81f-4257-9450-1085afd2c319` 在大量 `kind=reasoning` 的 `message.delta` 后，以 `RuntimeError: Didn't receive a response.completed event` 失败（末尾 #8196–8198）。因此把普通调用输出预留从 4,096 提高到 8,192 **尚未根治**流式终止异常；需要等全轮结束后统计发生率，并单独处理服务端非 `completed` 终态。不能把这题记为压缩修复成功。

已做一个无题目数据的受控现场复现：对同一 DeepSeek Responses API 请求“从 1 数到 100”，强制 `max_output_tokens=16`、`reasoning.effort=low`；原始流明确以 `response.incomplete` 结束，`incomplete_details.reason=max_output_tokens`。让当前 `DeepSeekResponsesProvider.stream` 处理同样请求，则精确复现 `RuntimeError: Didn't receive a response.completed event.`。这证明**现有 adapter 把供应商的正常不完整终态错误地抹成了泛化异常**；它不能单独证明第 15 题的底层原因也一定是额度耗尽，因为那题原始 SSE 终止事件未被持久化。

第三轮修复：OpenAI-compatible Responses adapter 现在明确识别 `response.incomplete`、`response.failed`，不再交给 SDK 的 `get_final_response()` 产生模糊异常；DeepSeek 普通调用默认输出预留为 16,384（摘要仍为 8,192，且 `minimal` 思考）。同一个受控请求再次实测，得到 `ModelResponseIncompleteError: Model response incomplete: max_output_tokens`。这提高诊断可核对性并降低额度耗尽几率，但有限额度下仍可能发生不完整响应，不宣称从数学上消灭它。

第三轮 42 题完整复测正在运行，目录：`D:\my-agent\workspace\public-benchmarks\gaia\20261008-gaia-retest-v3`；题目选择和启动参数与第二轮相同。新增/变化文件 SHA-256：`deepseek.py` 为 `D73E7FD9A18696E66D2AC7B9501BA733F03813FCF43D4EDA7CC21290F0EE6EC3`，`openai.py` 为 `0C23267878254F92FA6FFF62F88AB3B115ACE81DA4B21108F85D22CE77AB5FBD`，`errors.py` 为 `4D9A840869FA7225CDAB228700CA7019D9C0162453A893DFD0E820A4C3A96759`；其余运行路径关键文件沿用上表哈希。结果待补。

第三轮代码回归：专项 23 通过；全量后端 **351 通过、9 跳过**（81.38 秒）。

第三轮执行环境异常（2026-10-08 追加）：运行跨夜时出现长时间无事件推进，进程未退出。事件库显示题 `50ec8903-b81f-4257-9450-1085afd2c319` 的末次推理片段在 `2026-10-07 16:15:34 UTC`，直到 `19:25:33 UTC` 才记录 `wall_time_seconds` 耗尽（观察值 11,446 秒）；题 `5188369a-3bbe-43d8-8b94-11558f909a08` 的 `model.started` 在 `2026-10-07 19:25:35 UTC`，到 `2026-10-08 01:25:35 UTC` 才记录预算耗尽（观察值 21,600 秒）；随后题 `5a0c1adf-205e-4841-a666-7c3ef95def9d` 在第一次模型调用经过约 21 分钟后报三次超时。**运行环境暂停是最可能的解释，但仅凭事件日志不能排除网络或供应商长时间无响应。**这三题不能直接归因于 Agent 设计，也不能用于无干扰前后成绩比较。原始事件及长耗时保留，后续单独重试并如实报告；第三轮其余题继续执行。

## 完整 42 题复测结果

第三轮已完成，评测器退出码 0。`manifest.json`、`results.json`、`predictions.jsonl` 的题目 ID 均为相同顺序的 42 个、无重复；元数据和选择条件与基线相同，**0 个评测器错误**。原始报告：**13 正确、1 完成但答错、18 运行失败、10 审批暂停**。本地子集正确率 `13/42=31.0%`，基线为 `8/42=19.0%`；不把它称作 GAIA 官方榜单成绩，且受前述 3 题环境中断影响，不能把分数差完全归因于代码修复。

18 个运行失败由事件库重算为：轮数耗尽 15、单题时间耗尽 2、`ModelProviderError` 1（该题发生在异常时间段，底层为三次 TimeoutError）。**42 题中 `context.compaction_failed` 为 0，且 `context.compacted` 也为 0；原基线有 12 次压缩失败。**这是校正模型真实窗口后不再过早压缩的结果，**不能**单凭这轮宣称端到端压缩成功；后者另有合成边界测试和真实 DeepSeek 摘要烟测。完整运行未再出现旧式“缺少 `response.completed`”异常。10 个审批暂停对应 `run_command` 6、`web_download` 2、`web_fetch` 2；评测器仍只核准 HTTPS 只读网页读取，未批准这些动作。

本轮记录 3,601,612 输入 token、92,626 输出 token、200 次经评测器核对的网页只读审批。逐题耗时合计 37,063,387.92 毫秒，其中跨夜异常贡献了大部分，不宜当作正常运行性能指标。

第三轮现场 SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| `manifest.json` | `20196DEF9379ED772728255EEDFEA232CDC7DB575EA897DCF6E1FE5648BA3D9D` |
| `results.json` | `B084A68861E6D9103FFAF69A942D12C4677AADC7F3A19210140DAD4EDBB1CD42` |
| `predictions.jsonl` | `72EDA05ED229F21C0E2FC434B28FCAE4291AC450A11676CFBE88A78B027A6601` |

可在本机运行 `.venv\Scripts\python.exe scripts\inspect_gaia_reliability.py workspace\public-benchmarks\gaia\20261008-gaia-retest-v3` 独立重算上述状态、失败类别及文件哈希；加 `--task-id <id>` 可检查该题具体事件库。注意原始完整运行使用的评测器脚本哈希仍是上表 `4FD253...`；完成后为精确重试新增了 `--task-id` 选项，**没有回写第三轮报告或事件库**。

## 环境异常三题独立复测

为避免从 42 题报告中偷偷替换分数，新增 `--task-id` 精确选择能力，已用 `--dry-run` 核对仅选中上述 3 个 ID。新脚本 `scripts/run_gaia_eval.py` SHA-256 为 `F95AF212A9F21B88D6F5C898D342BC8AA2FF67042E69D39731180663650D7686`，专项测试 8 通过；只读核验脚本 SHA-256 为 `616A94EF9CD729041E28576CC8E0D2BE79282AD00CB39FFBB6145D89BEEE26A8`。独立复测目录为 `D:\my-agent\workspace\public-benchmarks\gaia\20261008-gaia-environment-retest-3`，其余模型、轮数、时限、网络和审批参数与完整运行相同。结果为 **0 正确、2 失败、1 审批暂停、0 评测器错误**：第 1 题 `50ec...` 在 229 秒内的推理流发生 `ReadError`，第 2 题 `5188...` 停在正常审批边界，第 3 题 `5a0c...` 用尽 12 轮。此轮没有跨小时停顿，也没有摘要失败。文件 SHA-256：manifest `498A49900FA48361B06BF94FA9CA4FA717E92091D070CE1F7B9A795F6A122968`，results `B26F04006F5A94026AE7D6BF610D9052A1321C332609581C1DF1E357227EBB9C`，predictions `1C25BB837B654F33ECDA5C07BCA14FB5F2D8D5B51800FF6A69C1B5193ACF6235`。本轮**不覆盖**原 42 题报告。

第一题还暴露了一个可修复缺口：供应商连接在只输出了推理片段后断开，`ReadError` 被归类为不可重试，且网关因已转发推理片段而不敢重放。最新修复把 `ReadError` 等明确的传输异常归为可重试；DeepSeek adapter 在出现可见文本或完成事件前暂存推理片段，所以只有推理片段时断线可由网关安全重试，放弃的片段不会重复送给用户。一旦已出现可见文本，仍**不**重试，避免重复交付。合成流单元测试同时验证这两个边界。`src/my_agent/models/gateway.py` SHA-256 为 `67E39686238F9F9F5C0481B582E1B2C7725C1D485634D1D283C48EA78E9384A5`；`src/my_agent/models/providers/deepseek.py` 更新后为 `618E4E9BACEBE2420FD474904094E792C218ADD2B013312F8686330503A10888`。第 1 题的再次真实复验待补。

## 最后一次针对性复验与结论

先用上述安全重试修复重跑 `50ec...`，目录 `20261008-gaia-readerror-retest/`：1 题、0 正确、无评测器错误；首次模型调用连续三次达到 60 秒调用总时限，最终 `ModelProviderError: TimeoutError`。原始 manifest/results/predictions 的 SHA-256 依次为 `716D371EFFF7DD594C0483B12CCDCD0F4A33387A6A06890806282B262A1FCDA2`、`294E7E2188CC36E61556BA1E93D7682B3CBE0108A0F59E531464974E8046506E`、`F108DA7FD7037745DD43F54AC25071A7F15971485C307A66707EC6C8A59D5F9B`。同账号简短 DeepSeek 请求 6 秒返回，说明并非接口完全不可用；但不能排除单题请求的服务端延迟。

随后将已知 DeepSeek 模型的**应用默认**单次调用时限从 60 秒调至 120 秒，显式配置仍优先；这不是供应商物理限制。最后一次只重跑同一题，目录 `20261008-gaia-timeout-retest/`：**1/1 完成且答对，269,079.69 毫秒，0 评测器错误**。事件库有 1 次 `model.started`、1 次 `model.completed`、1 次 `run.completed`，无模型或摘要失败。该结果只证明此题在该次运行成功，不能保证所有网络波动都可恢复，也**不替换**完整 42 题原始的 `13/42`。manifest/results/predictions/events.db SHA-256 依次为 `8EB98E85E19530D2BCA530FE3BE1CFA82C1CE1C8EB174E326395CE4AD7FD7D77`、`39B3904536C8C453E472FEB583027E59209346C4271ABFF43199F1A1445B9B54`、`DF65DCBB89566779B29C594A99A61C460743A465179C9DEA9A482AA1A775AD35`、`396BAA5CB22A0D61C1361D47232A410BC7C22CD7F031C37A4E83D2CAC5E538A7`。

最终代码对应的 `deepseek.py` SHA-256 为 `90D676CAC6D7B57173120536F3B6A643A881540600885A9A69AC87112557B8E2`，`bootstrap.py` 为 `3C472814333E115E1DD382BFC412613ED32B50C7EEF93B4867897EFE23B9B220`，`gateway.py` 沿用上文哈希。全量代码测试 **352 通过、9 跳过**；Ruff、Pyright、`uv lock --check`、`git diff --check` 通过。**最后的网络重试与 120 秒超时改动只做了模拟断线测试和单题真实复验，尚未用最终代码重新跑完整 42 题；13/42 属于第三轮代码快照。**仍未解决的不是这次发现的压缩 400，而是能力边界：原 42 题中 15 个轮数耗尽、10 个审批暂停和 1 个完成但答案错误；供应商连接在已交付可见文本后断开时不自动重放，以免重复输出。
