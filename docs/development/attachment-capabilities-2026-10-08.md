# 工作区附件能力补齐与验证记录（2026-10-08）

## 范围和边界

本轮按已确认的方案实现工作区附件读取：DOCX/XLSX/PPTX 的文本与表格分页、火山引擎 `deepseek-v4.1-flash` 原生看图、独立音频转写，以及只在 GAIA 评测器中生效的窄范围审批选项。用户直接上传图片、图片生成、嵌入 Office 的图片识别、扫描 PDF OCR 均不在本轮范围。没有改动正常 Agent 的 R2/R3 审批策略。

基线是 `docs/development/gaia-volcengine-v41flash-level1-full-2026-10-08.md` 中的 53 道 Level 1 单次运行：33/53；11 道附件题只有 TXT 那道完成，10 道因命令审批暂停。此处的单题复验**不能**合并成新的 53 题正确率。

## 实施记录

1. `inspect_file` 增加 DOCX 段落/表格、XLSX 工作表/行、PPTX 幻灯片文字/表格的解析；使用 `start`、`limit`、`section`、`char_offset` 分页，并返回 `next_start`、`next_char_offset`。对于不支持的 PNG/MP3 等格式，先检查扩展名，再解析文本，避免过去的误导性 `UnicodeDecodeError`。Office ZIP 容器限制成员数和解压总字节数。
2. `view_image` 只读取工作区 PNG/JPEG/WebP，校验格式、大小、像素数、路径与 SHA-256。工具事件只存图片引用和元数据；模型适配层在请求边界重新读取并核验文件，把 `input_image` 发送给火山 Responses API。文件变化时提示重新调用。上下文预算为图片额外预估 8192 tokens。
3. 第一次图片端到端运行暴露了真实缺陷：同一个 token 估算被工具结果内联策略复用，额外 8192 tokens 使仅 451 字节的图片引用被错误地归为“大结果”，替换成 `tool-result://` 预览，模型未得到图。现将“结果内联时的文本预算”和“模型请求时的媒体预算”分开，增加工具执行器回归测试。修复后图片引用不再被替换，后续模型请求能正常完成。
4. `transcribe_audio` 独立于主模型，使用火山 Agent Plan 的 `doubao-seed-2.0-mini` 音频输入；MP3/WAV/M4A 最大 10 MiB。原始音频 Base64 只在网络请求中构造，不写事件；只返回最终转写，不返回推理内容。该工具为 R2，正常运行仍须审批。官方接口形状参考 [火山 Responses API](https://docs.volcengine.com/docs/ark/create-model-responses-api?lang=zh) 与 [Agent Plan 模型列表](https://docs.volcengine.com/docs/ark/agent-plan-enterprise-opencode?lang=zh)。第一次直接探测实际返回 completed，但探测代码误用 SDK 不存在的 `output_text` 属性；改从 `output[].content[].text` 提取后，第二次探测成功。
5. GAIA 评测器增加 `--approve-attachment-audio`：只对本题复制的同名音频附件和精确动作摘要批准。另增加 `--approve-sandboxed-commands`，仅与 `--sandbox-backend container` 配合且 Docker daemon 运行时，才逐次批准 R2 `run_command`；R3 不批准。当前机器 Docker daemon 未运行，因此没有启用该命令跳批路径，普通本地进程模式不会跳过审批。
6. 一次带 `--web-search-backend exa` 的复验因当前进程没有 Exa key，在配置校验时失败，未启动模型；评测器此前会先创建空输出目录，现将配置校验移到目录创建前。更新依赖锁定和配置文档。现有未提交工作区改动均保留，本轮没有提交或推送。

## 本地验证

- 单元/集成全套：`uv run --extra dev python -m pytest -q` → **399 passed, 9 skipped**（新增审批边界测试和媒体预算修复后完整重跑）。
- 本轮改动路径的 Pyright：0 errors。全项目 Pyright 另有此前未纳入本轮改动的 `scripts/probe_volcengine_arkruntime.py` SDK stub/类型告警，不能宣称全项目类型检查通过。
- Ruff 检查通过；`git diff --check` 无空白错误，仅 Windows CRLF 提示。
- 合成文件测试验证 DOCX/XLSX/PPTX 解析、XLSX 字符续页、图片引用及内联、路径越界拦截、音频只取最终文本、评测审批边界。
- 独立视觉烟测：将同一张 GAIA 算术截图复制到 `workspace/vision-smoke-20261008/example.png`，调用真实 CLI：`my-agent run 'Use view_image on example.png. Is there a cake pictured? Answer only yes or no.' --provider volcengine --model deepseek-v4.1-flash --max-wall-time-seconds 120`（设置独立 `MY_AGENT_WORKSPACE`、`MY_AGENT_DATABASE_URL`）。运行 `bba5f766-f7ea-4102-baf7-9f76641076d0` 完成并回答 `Yes`；`events.db` 明确记录 `view_image` 提议、成功结果和 `run.completed`。图片本身确有蛋糕。事件库 SHA-256：`fdd3c693987ff69b430e22448a09d384edd1347cb82df01804ebf0889e9c0f3f`。这验证了简单视觉识别闭环，但不代表复杂图片题正确率。

## 真实 GAIA Level 1 单题现场

均使用当前本地已授权验证集、`deepseek-v4.1-flash`，每题最多 12 轮/300 秒；`results.json`、`manifest.json` 与 `cases/<task_id>/events.db` 保存在各目录。以下是单次诊断复验，不表示总体分数变化。

| 格式 / task ID | 现场目录 | 终态 | 可核对现象 |
| --- | --- | --- | --- |
| DOCX `cffe0e32-c9a6-4c52-9877-78ceb4aaa9fb` | `workspace/public-benchmarks/gaia/20261008-office-docx-probe-v1` | 完成、答对 | 1 次 `inspect_file`，无审批或工具失败 |
| XLSX `7bd855d8-463d-4ed5-93ca-5fe35145f733` | `workspace/public-benchmarks/gaia/20261008-office-xlsx-probe-v1` | 完成、答对 | 1 次 `inspect_file`；另有 6 次 `calculate`，其中 1 次参数错误后自行恢复 |
| MP3 `99c9cc74-fdc8-46c6-8f8d-3ce2d3bfeea3` | `workspace/public-benchmarks/gaia/20261008-multimodal-audio-probe-v1` | 完成、答对 | 1 次 `transcribe_audio`，评测器精确批准 1 次，无命令 |
| PPTX `a3fbeb63-0e8c-4a11-bff6-0e3b484c3e9c` | `workspace/public-benchmarks/gaia/20261008-office-pptx-probe-v1` | 暂停、未评分 | `inspect_file` 两次都成功提取 8 页文字；模型随后提议 `unzip -l`，本地 R2 命令保持待审批。不是 PPTX 解析失败 |
| PNG `9318445f-fe6a-4e1b-acbf-c68228c9906a` | `workspace/public-benchmarks/gaia/20261008-multimodal-image-probe-v4` | 暂停、未评分 | `view_image` 成功且未转为大结果；后续模型调用正常，最终提议 `run_command` 并待审批 |
| PNG `cca530fc-4052-43b2-b130-b30968d8aa44` | `workspace/public-benchmarks/gaia/20261008-multimodal-image-probe-v5` | 暂停、未评分 | `view_image` 成功，随后调用 `web_fetch` 并获评测器批准，最终仍提议 `run_command` 待审批 |

图片修复前的现场还保留在 `20261008-multimodal-image-probe-v1` / `v3`：`view_image` 的 451 字节结果被错误标记 `truncated=true` 并替换为 `tool-result://`。修复后的 `v4` / `v5` 可核对 `large_tool_results` 不再包含 `view_image`。`v2` 启动时因当前进程未配置 Exa key，在创建空输出目录后预检失败；没有产生题目运行，未计入结果。

上述结果文件 SHA-256，便于现场未改变时核对：

| 现场 | `results.json` SHA-256 |
| --- | --- |
| audio-v1 | `a883dcb9f94742c740cc1f28d8f78c489c973e44a64431776b8e91b19cc66bd2` |
| docx-v1 | `156e4d3b3cebd24190e5c9c0b5ba20fa83681c83f2cbd656a187e51bfd5eea99` |
| xlsx-v1 | `605b8a537281825cddc01c8ba0176eb94e0dbb3e31144707be02cc5a5bfc03cf` |
| pptx-v1 | `3f230734b8f55b9f606d194b313de3d7260d1d63f79b4c7938d5532426b95f48` |
| image-v4 | `557cb5ac7112d82af0cdb53a9d0eeadeb92420c14c7e1c23002b33d16e00e148` |
| image-v5 | `a87bc9e4abfce5a91df5ff63aa187992821f87d7bf86bd5719fdc1ac2bfd3a70` |

复核例：`uv run --no-sync python -m scripts.audit_gaia_runs workspace/public-benchmarks/gaia/20261008-multimodal-image-probe-v4`；单题事件库保留完整工具调用、结果及暂停动作。

## 尚未证明的部分

- 两道真实 GAIA 图片题都因后续命令审批暂停，故不能宣称这两题答对，也不能据此声称复杂视觉推理准确率提高；独立烟测只证明看图与简单识别闭环。
- PPTX 文字提取已在真实附件上通过，但该题因模型进一步要求通用命令而未完成。容器命令跳批分支有单元测试与安全前置检查，当前环境没有运行中的 Docker daemon，尚无容器端到端证据。
- 尚未重跑完整 53 道；不能把本轮 3 道答对与旧的 33/53 简单相加。
