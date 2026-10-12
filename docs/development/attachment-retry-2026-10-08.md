# 三道未完成附件题复跑记录（2026-10-08）

基于 `docs/development/attachment-capabilities-2026-10-08.md` 的实现，原样复跑当时未完成的 3 道 GAIA Level 1 附件题。模型仍为火山 Agent Plan `deepseek-v4.1-flash`；每题最多 12 轮、300 秒；启用既有 HTTPS 网页只读审批，但**没有**跳过本地 `run_command` 审批。每道题均使用新的独立工作区和事件库，未覆盖前次现场。没有改题目、标准答案、评分器或 GAIA 指令。

| 题目 / 新现场 | 结果 | 可核对的最后一步 | `results.json` SHA-256 |
| --- | --- | --- | --- |
| PPTX `a3fbeb63-0e8c-4a11-bff6-0e3b484c3e9c` / `workspace/public-benchmarks/gaia/20261008-retry-pptx-v2` | 暂停，未评分 | `inspect_file` 成功提取 8 页文字；`search_workspace_text` 跳过二进制 PPTX；模型随后要求 `python3 -c` 读取 ZIP 中的备注/slide XML，等待 R2 命令审批 | `c23697b71734b0eb872c3735fef1ad9f524a2affdabe0eeee3c63143e665dccd` |
| 算术截图 `9318445f-fe6a-4e1b-acbf-c68228c9906a` / `workspace/public-benchmarks/gaia/20261008-retry-image-math-v2` | 暂停，未评分 | `view_image` 成功、图片引用保持内联；模型随后要求 `python3 -c 'import PIL, sys; print(PIL.__version__)'`，等待 R2 命令审批 | `ed1fb236c11fce9431d02403994deb7e13965ef977382671ceeb7eb8dc445bd8` |
| 棋盘图片 `cca530fc-4052-43b2-b130-b30968d8aa44` / `workspace/public-benchmarks/gaia/20261008-retry-image-chess-v2` | 暂停，未评分 | `view_image` 成功；模型长时间推理后要求 `python3 -c 'import sys; print(sys.version)'`，等待 R2 命令审批 | `54ab7b746187911b3df3adddb79d4c71ed3aa5ae5fc444b834da7c9219b0fb57` |

复核例：`uv run --no-sync python -m scripts.audit_gaia_runs workspace/public-benchmarks/gaia/20261008-retry-image-chess-v2`。每个现场还包含 `manifest.json`、`predictions.jsonl` 和 `cases/<task_id>/events.db`；数据库中可核验原始工具参数、工具结果与审批预览。

结论：这次复跑 **0/3 完成，3/3 因 R2 命令审批暂停**。这不是三道题答错，更不能把它们计入正确率；也不是旧的附件解码异常。模型在可用的只读附件工具之后仍主动转向通用命令：PPTX 想查潜在备注/内部 XML，两道图片题想探测本地 Python/Pillow 环境。另用 `python-pptx` 对原 PPTX 做只读检查，8 页的备注文本均为空；该检查没有替 Agent 完成题目。当前本机 Docker daemon 未运行，因此没有启用评测器的“仅容器内 R2 命令逐次批准”选项。直接批准本地通用命令会跨过已确认的审批边界，不作为本轮复跑的默认行为。

可能的后续方向是：提供更完整的只读文档检查能力（如 PPTX 备注明确纳入解析）和图片局部放大/裁剪入口，减少模型调用通用命令的动机；或在 Docker 隔离可用时使用评测专用命令审批，观察这些题的实际终局。两种方向仍需单独验证，不能从本次暂停结果推断一定会答对。
