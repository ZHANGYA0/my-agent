# GAIA Level 1 全量可靠性复验：实施与现场记录

日期：2026-10-09。目标是先解决剩余失败中的通用能力缺口，再用同一版本一次性运行 GAIA 2023 validation Level 1 全部 53 题。题目、附件和标准答案均来自本机已授权的数据集；不修改数据或评分器。真实 LLM 使用火山引擎 `deepseek-v4.1-flash`，公开检索使用 Exa。API 密钥只从用户环境变量读取，不写入本记录或事件。

## 问题现场与设计决策

1. **计算题停在审批。** 先前棋局、组合优化和无搜索表格题都请求 `run_command`。本地后端是宿主机进程，评测器不能据此自动批准。Docker Desktop 启动日志显示 `sailor-ingest.sock` 无法移除，Linux daemon 不存在；尝试移动这个 2026-09-20 留下的 0 字节 socket 也被系统拒绝，未删除文件或重置 Docker。
2. **隔离替代方案。** 本机 Ubuntu WSL2 的 Bubblewrap 实测可用。新增可选 `wsl_bubblewrap` 后端：独立挂载、网络、PID 命名空间；只挂载单题 workspace、Linux 运行库和可选只读 Python 环境；清空继承环境；限制 CPU、地址空间、单文件大小及执行时间。评测器自动审批计算命令前必须实际预检：不能看到 `/mnt/c` 或 `/home`，没有 `WSL_INTEROP`，不能连公网，workspace 的只读挂载有 `ST_RDONLY`。本地 `local` 模式仍拒绝自动审批。它不是有 cgroup/镜像治理的生产容器。现场：`20261009-wsl-sandbox-preflight`、`20261009-wsl-venv-preflight`、`20261009-wsl-readonly-preflight` 的 manifest，以及 `20261009-wsl-computation-retry-v1` 每题事件。
3. **隔离环境缺计算库；硬币题有题面歧义。** 首次两题试跑中，棋局 3 次 `run_command` 自动审批，但 `chess`、`PIL` import 不存在；棋局 300 秒失败。硬币题 3 次命令执行、112 秒完成，按题面允许空盒时算得 12000（标准 16000）。后续逐条核对发现原版谜题约束是“每个盒子至少 2 枚”，而 GAIA 改写成“一个盒子至少 2 枚”；枚举分别得 16000 与 12000。这是题面歧义，不该归咎于计算器或通过硬编码修正。WSL 后续用独立虚拟环境安装 `scripts/wsl-sandbox-requirements.txt` 的只读计算依赖，挂载后已实测可 import `chess`、`PIL`、`networkx`。没有给模型联网安装包的权限。
4. **密集截图重复项遗漏。** 原图的段落里 `30/5` 出现两次；先前无搜索复验漏掉一次。根据 [RapidOCR 官方用法](https://rapidai.github.io/RapidOCRDocs/main/en/install_usage/rapidocr/usage/) 实测本地 OCR 能分别识别两行。新增可选 `vision-ocr` 依赖和 `read_image_text`，返回逐行文字、置信度、原图坐标与分页，支持受限裁切。图片哈希及尺寸仍由现有读取边界验证；OCR 的分数上下排版可能误读，需与像素核对。
5. **研究不收束。** 彩色表格题的首轮隔离复验在 300 秒内执行了 8 次图计算，最后仍超时。运行时原本只在“最后一轮”禁用新工具；现将持续至少 120 秒的任务在剩余 60 秒时也转入最终综合，保留工具契约但要求 `tool_choice=none`。模拟时钟测试验证最后仍能根据已有工具结果答复。真实全量运行才包含此改动，早启动的四题批次不能拿来验证它。
6. **评测污染。** 早期单题里出现搜索 GAIA 原题或公开评测日志。评测指令现要求搜索底层事实和一手来源，禁止搜题目原文、Task ID、答案和评测日志。这个指令不能技术性阻止污染，结果仍需逐题审计；绝不把跨批次最佳题数当单次正确率。
7. **重复图片放大上下文。** `view_image` 曾让所有历史图片结果在每次模型请求中重新加载像素，反复裁切的题会把低价值旧工具结果叠加到输入。现在只让最近 3 次成功图片读取继续携带像素，按时间把更旧的结果替换为可重新打开的路径/区域提示；事件库里的原始结果和工作区图片都不删除。单元测试验证模型请求变短、调用 ID 不变、事件状态可恢复。三次只是简单近期保留策略，不声称是最优视觉记忆容量。

## 验证阶段

- 项目回归：最终一次 `413 passed, 9 skipped`（新增图片结果过期与诊断审批测试后）；定向安装后回归 `20 passed, 1 skipped`；新增最终时限收束测试 `18 passed`。变更文件 Ruff 与 Pyright 检查通过。唯一测试警告是现有 Starlette/httpx deprecation。
- 隔离预检：`--sandbox-backend wsl_bubblewrap --approve-sandboxed-commands --dry-run` 成功；直连网络返回不可达，宿主挂载隐藏，工作区只读模式已核对。另用 5 秒睡眠命令验证 1 秒执行时限返回 `timed_out=True`。
- 53 题 dry-run 首次没有把用户级 Exa 密钥导入当前进程，配置校验明确失败，未创建输出目录；仅在该命令的进程环境中加载既存密钥后，`20261009-full-53-preflight/manifest.json` 显示准确选中 **53** 题。密钥值没有进入命令输出或文件。
- 全量批次的 manifest 新增 `code_snapshot_sha256`：对本次 `src/my_agent` 可执行源码、评测入口、`pyproject.toml` 和 `uv.lock` 按路径及内容取 SHA-256。因为工作树尚有未提交改动，仅记录 Git commit 不足以复现本轮代码。
- 首次两题真实计算试跑：`workspace/public-benchmarks/gaia/20261009-wsl-computation-retry-v1`，0/2 正确；其作用是把审批阻塞与缺依赖/错误建模分开。`results.json` 和各题 `events.db` 保留。
- 四题诊断批次：`workspace/public-benchmarks/gaia/20261009-computation-ocr-retry-v2`，原始计分 **1/4**；该批次启动早于最终时限收束和旧图片结果替换改动。表格题 300 秒超时、8 次命令审批；密集截图题完成但只漏掉重复 `30/5`，没有选择 OCR；棋局题 300 秒超时、6 次命令审批，已成功 import `chess`。硬币题 238 秒给出 16000，但模型搜索到原版“每盒至少 2 枚”的来源，搜索结果还命中公开 GAIA 答案资料，故**不能计入干净独立正确数**。
- 新增只读 `scripts/audit_gaia_search_leakage.py`，按事件扫描网页查询与返回内容中的明确答案源标记。对四题诊断批次运行，硬币题被标记，其他三题未被标记。它是保守启发式，未标记不代表已经证明无污染，仍需阅读具体现场。
- 密集截图离线对照：`20261009-image-ocr-no-web-v3` 首次在 73.5 秒处因 `web_fetch` 审批暂停，未得到可评分答案。随后评测入口新增仅用于诊断的 `--deny-web-reads`，只拒绝与待批调用精确匹配的网页工具请求，不会自动授权其他操作，也不能与 `--approve-web-reads` 同用。`20261009-image-ocr-no-web-v4` 单题完成、**1/1 正确**、0 审批、0 网页请求、15 次 `view_image` 和 5 次 `read_image_text`；输出包含两次 `30/5`，见 `predictions.jsonl` 和事件库。耗时 246.4 秒，说明答案正确但视觉核对仍较慢。这只是诊断对照，不计入全量分数。
- 首次全量启动 `20261009-full-53-v1`：manifest 选中 53 题、源码指纹 `9021435ecdacba9d8181a140d1a9569bd9be521a546ec29f9426e9f5d67e2c75`。前几题中任务 `23dd907f-1261-4488-b21c-e9185af91d5e` 在第 6 轮请求 `web_download`（公开 HTTPS PDF、保存到本题 workspace 的新文件）时暂停；已有评测审批规则只覆盖网页读取与搜索，未覆盖受限下载。因此主动停止这批未完成运行，保留它的 manifest/results/事件现场，不能当作 53 题分数。随后给评测器增加精确调用匹配、HTTPS、目标路径限制在该题 workspace、新文件及 25 MB/60 秒上限的下载审批，默认生产审批机制不变；定向测试 12 项通过，Ruff/Pyright 通过。先单题复验，再重新开完整批次。
- 下载单题复验 `20261009-web-download-retry-v1`：真实运行已自动批准 1 次 `web_download`，也批准 17 次网页读取和 2 次隔离命令，**不再暂停**。但第 12 个模型回合要求终局综合时，火山引擎模型仍返回 `run_command` 和 `list_workspace_files` 调用；运行时按约束拒绝执行并以 `Model returned tool calls despite tool_choice=none` 失败。事件 `4698`/`4699` 留有现场。这是通用的终局收束缺口，不应据这道题定制答案。修复为终局请求不再提供工具 schema，同时保留 `tool_choice=none` 及对伪造工具调用文本的拒绝；变更只影响最后一轮或剩余不到一分钟的综合回合。后续 `20261009-web-download-retry-v2` 复验此处。
- 第二次单题复验 `20261009-web-download-retry-v2`：再次自动批准 1 次下载、13 次网页读取和 2 次隔离命令，未暂停，也不再返回类型化工具调用；但第 12 轮的纯文本是 Ark/DeepSeek 的畸形 DSML 工具调用标记（`<����DSML���� calls>...invoke name="run_command"`），旧识别器只匹配 `tool_calls` 因而错误地将其标为 `run.completed`，无可评分答案。扩展为识别 `calls`/`tool_calls`/`invoke` 变体并拒绝把它当用户答案。更重要的是，本题的下载 PDF 有 **622 页**：`web_fetch` 与 `inspect_file` 分别因超过旧 100 页硬限报错，`search_workspace_text(path=PDF)` 又把文件当目录报错，逼模型重复换工具直至轮次耗尽。现让 `inspect_file` 按 PDF 页码有界读取（每次最多 20 页、可续 char offset），`search_workspace_text` 支持指定单个 PDF 的逐页关键词查找（每次最多 100 页、cursor 续扫），同时支持指定单个 UTF-8 文件。对现场 PDF 直接测试：可读取第 101–102 页，关键词在前 100 页找到 3 处且可从第 101 页续扫。回归测试用合成 103 页 PDF 验证第 102 页读/搜及分页，不依赖本题答案。
- 第三次单题复验 `20261009-pdf-longform-retry-v3`：20 轮/300 秒，真实调用 PDF 搜索和分页读取，先前的本地 PDF 失败不再出现；仍以 `Model emitted tool-call markup instead of an answer` 失败，故不误报完成。事件显示模型用了 13 次隔离命令尝试解析 PDF 原始对象。题目询问“哪些诗节的行有缩进”，文本抽取不能证明排版。遵照 PDF 视觉校验流程，先用 Poppler 渲染并目视检查现场 PDF 第 31 页，发现这一版本的页面并没有明显缩进；不能据此反推题目答案。随后参考 [pypdfium2 官方 API](https://pypdfium2.readthedocs.io/en/stable/python_api.html) 增加可选 `vision-pdf` 和 `view_pdf_page`：只渲染当前工作区 10 MiB 内 PDF 的指定页，限制为 2500 万像素，将 PNG 保存在工作区并通过现有哈希校验的图片输入路径送给视觉模型，事件不存像素。直接在该 622 页 PDF 上渲染第 31 页为 1020×1320 PNG、165163 字节，目视与 Poppler 结果一致。另用合成双页 PDF 验证模型输入转换和越界保护。
- 第四次单题复验 `20261009-pdf-vision-retry-v4`：模型主动调用 `view_pdf_page` 两次，至第 7 轮工具错误为 0，证实了 PDF 像素进入真实推理链路。但它随后请求明文 `http://archive.org/...`；评测器仅自动批准 HTTPS，所以这次安全地暂停，未输出答案。为避免无人值守评测被此类非批准动作卡住，新增 `--deny-unreviewed-actions`：若待批工具调用及预览精确一致、又不满足明确的安全审批白名单，就记录拒绝并继续 Agent；不执行该动作、不扩大权限。评测审批/拒绝循环上限随 `max_turns` 扩展，避免固定 24 次过早停住。普通 Agent 的权限策略不变。终局 DSML 标记检测、PDF 搜索与视觉查看均有回归测试；本题仍可能因版本排版歧义而答错，不能把工具链验证等同于正确率提升。
- 第二次全量批次 `workspace/public-benchmarks/gaia/20261009-full-53-v2` 已完成：manifest 精确选中 **53** 题，源码指纹 `b1ecda7ec9a984feb9c8330b0289dd8337abb396e3a3c926b6797d8cc4aea64c`，`deepseek-v4.1-flash`，20 轮/300 秒，Exa，WSL Bubblewrap，受控网页/下载/音频/命令审批，其他待批动作拒绝并继续。原始计分 **40/53**；9 题运行失败（5 题终局输出 DSML 工具标记、4 题到达单题时限），另 4 题完成但答错。启动前完整回归 `418 passed, 9 skipped`，变更源码 Ruff/Pyright 无错误。其 `manifest.json`、`results.json`、`predictions.jsonl` 和逐题 `events.db` 均保留，不与其他批次拼接。

## v2 之后的通用可靠性修复与完整复验

以下每个批次都是独立现场；中途停止的批次不统计为全量成绩。密钥只存在进程环境，不写进 manifest、文档或事件。

| 批次 | 目的与结局 | 源码指纹／统计口径 |
| --- | --- | --- |
| `20261009-full-53-v3` | 验证终局 `tool_choice=none` 修正；运行 3 题后发现逐 token 事件落库成为主要延迟，主动停止并保留现场。 | 不是全量成绩。 |
| `20261009-full-53-v4` | 加入流式 delta 有界合并后重启；约 10 题后再次观察到提供商偶发 DSML 文本工具调用，主动停止并保留现场。 | 不是全量成绩。 |
| `20261009-full-53-v5` | DSML 终局增加一次结构化 JSON 恢复；完整运行 53 题。 | 指纹 `26fd11cce643a320c22b0ec6f321fb2f07dff422c5e5bdeccaebe7408274b673`；原始 **44/53**，49 完成、4 失败，0 暂停、0 评测器错误。 |
| `20261009-full-53-v6` | 加入保留终局时间及直接结构化终局；完整运行 53 题。 | 指纹 `636851b62a7c92a6ad6fb8064d89164f9f91d029619815c1269bf6ae7528bf40`；原始文件记 **41/53**，53 完成、0 失败、0 暂停、0 评测器错误。此原始分数受评分器缺陷低估，见下文。 |
| `20261009-full-53-v7` | 修复结构化终局评分接口后，用相同 53 题、模型、工具和预算重新运行。 | 指纹 `3f5418fb59683ef0990e4ddeca6b466b1de5d4279c3c8c64d1377b0971189850`；原始 **48/53**，52 完成、1 时间失败、0 暂停、0 评测器错误。 |
| `20261009-full-53-v8` | 基于官方模型参数，实验性地仅在终局关闭 DeepSeek V4.1 Flash 的深度思考；其他配置不变。 | 原始 **43/53**，53 完成、0 失败、0 暂停、0 评测器错误；正确率明显低于 v7，故撤回实验性默认设置。 |

### 可复查的问题现象、改动与证据

1. **禁用工具的终局仍出现工具调用。** v2 的 5 题出现文本形态 DSML（并非可信的结构化工具调用），不能当作答案，也不能执行。Provider 修正为即使 `tools=[]` 仍向 Ark 传 `tool_choice=none`；真实保存现场重放两次均得到正常文本，但 v4 表明仍有概率性 DSML。因此运行时只在确认当前已无可用工具且检测到该标记时，最多追加一次无工具、JSON 对象格式的恢复调用；调用、用量、失败均单独进入事件，解析失败不伪造答案。单题 PDF `23dd907f` 和网页题 `a1e91b78` 在 v5 经此路径完成。回归测试位于 `tests/unit/test_tool_choice.py`、`tests/unit/test_run_budgets.py`；真实重放脚本是 `scripts/replay_volcengine_terminal.py`。
2. **逐 token 持久化导致明显额外延迟。** v2 的一个长回复约产生 10,615 个 `message.delta` 数据库写入，首轮耗时约 256 秒。运行时改为首片立即发出，此后满 256 字符或 0.2 秒刷新，模型输出类别切换、完成和异常时也刷新。5,000 个极短 delta 的单测产生不足 100 个持久事件，全文保持一致；真实 `20261009-stream-batching-ec09` 单题复验约 170 秒、684 个 delta，运行完成但答错。此证据只支持降低事件写入开销，不代表模型推理能力提高。
3. **终局时间被研究耗尽。** v5 的 4 个失败全在时间边界：`c365c1c7`、`ec09fa32` 直接耗尽，`7673d772`、`cca530fc` 在迟到的 JSON 恢复里超时。v6 从当前模型配置的 120 秒调用时限推导 120 秒终局保留，在 300 秒单题预算中不再把所有时间花在工具研究；早期慢请求可能提前取消并记录 `terminal_reserve`，然后进入无工具 JSON 终局。`7673d772`、`c365c1c7`、`ec09fa32` 和 `cca530fc` 的 v6 事件都可见该机制或最终完成，v6 **53/53 均到达 `run.completed`**。这解决了运行可靠性，但是否答对要另行评分；120 秒保留不是已证明最优的准确率阈值。
4. **评分器漏计结构化答案。** v6 的 `7673d772` 事件 `run.completed` 已有输出 `inference`，最后 `model.completed` 是 `{"final_answer":"inference"}`，但旧 `extract_final_answer` 只接受 `FINAL ANSWER:`，于是 `predictions.jsonl` 写空串、记错。只读脚本 `scripts/audit_gaia_structured_grading.py` 对 v6 的原始 53 份事件重新评分得 **46/53**，有 5 道从错判改为正确，另 3 道只从格式不合格改为合格而仍答错。脚本不修改 v6 原始文件。现仅在最后结构化模型答案具有唯一 `final_answer` 字符串字段，且与最终运行输出完全一致时，评分器接受无文本标记的答案；任意 prose、旧工具结果或不匹配 JSON 仍不能得分。对应测试 `tests/unit/test_gaia_public_eval.py`。
5. **公开基准答案污染。** 只读 `scripts/audit_gaia_search_leakage.py` 在 v5 标记 7 题（其中 6 题原始答对），v6 标记 5 题（5 题原始答对）。人工复核 v5 中多条搜索结果直接含 GAIA 题目与答案；`dc22a632` 的标记也可能是无关题目的误报。v6 的 46/53 是*公开联网原始正确率*，不是经污染剔除的独立能力分数；简单用 46−5=41 只能作为“未被该启发式标记的正确题数”，不能保证 41 题完全无污染。不要把不同批次的最佳成绩拼接。

v6 修复评分口径后仍有 7 题未答对：`3cef3a44`、`4b6bb5f7`、`7d4a7d1d`、`9318445f`、`c365c1c7`、`cca530fc`、`e142056d`。逐题事件显示不同原因：`3cef3a44` 只做 2 次搜索便给出错误答案；`4b6bb5f7` 的 BBC 域名在本机 DNS 指向非公网地址，直连正确地被拒，Exa 虽取得约 86 KB 剧本但模型没有使用已提供的 `tool_result_read/search` 深入读取；`7d4a7d1d` 做 25 次搜索仍给出错误年份结果；`9318445f` 做 31 次图片局部读取和 3 次 OCR 仍漏算密集重复项；`c365c1c7` 混淆历史地名与现行政区；`cca530fc` 做 33 次图片读取仍无法可靠判定棋局；`e142056d` 本轮只做 1 次计算即答错，v5 则经过网页和计算答对，属于策略波动，不能据单轮断言是新代码退化。这些是剩余能力限制，不以标准答案硬编码修补。

v6 只读完整性核对：manifest 53 个 ID，`results.json` 53 条，53 个 `run.completed`，`inspect_gaia_reliability.py` 报告 53 完成、41 个*旧口径*正确、无失败。`manifest.json` SHA-256 为 `6a3b5ae075a2cb432bd2b709da9008dc780d943f015cff0e44546db3867e0be9`，旧口径 `results.json` SHA-256 为 `7fe41f076e175b7715c1a63f302f2e68e97632e5261969ddb4b0228fcbdbadb2`。修复评分器后回归 `424 passed, 9 skipped`；受影响文件 Ruff 通过、Pyright 0 error。完整 v7 的结果应单独列出，不能覆盖这些可核验的历史现场。

### v7 最终采纳版本与 v8 负面实验

- **v7 原始成绩：48/53。** 53 个 manifest ID、53 条 `results.json`、53 条 `predictions.jsonl`、53 份 `events.db` 完全匹配；重评分脚本给出 `original_correct=48`、`rescored_correct=48`、`changes=[]`，确认结构化终局评分在线生效。`manifest.json` SHA-256 `8524a8ac469e547af5acf57c66c7eaaf2e20b8a9548b849cc3b8f71cb3b39b27`，`results.json` SHA-256 `645305d772e59476745eabb13fcf68fb82c203adbd84caf5b6f8260307267edc`。
- **v7 的唯一运行失败：`7673d772`.** 第 16 轮正在生成时进入终局保留窗口，事件 `841 model.failed(category=terminal_reserve)`；第 17 轮无工具 JSON 终局从事件 `845 model.started` 持续约 120 秒，期间累计约 127,278 字符推理片段，却未形成完整最终响应；事件 `1410 model.failed(category=budget_exhausted)`、`1411 run.budget_exhausted(dimension=wall_time_seconds)`。这是真实模型尾部超时，不是文件、审批、解析或评分器异常。其余 4 题完成但答错：`46719c30`（20 轮、多源文献定位后标题不符）、`9318445f`（图片/OCR 后精确计数仍错）、`c365c1c7`（历史地名与现行政区定义冲突）、`cca530fc`（45 次图片读取中 9 次裁切越界，未可靠解出棋局）。逐题 `events.db` 保存全部工具调用及错误。
- **v7 公开答案风险：** `audit_gaia_search_leakage.py` 标记 7 题，且 7 题都在原始 48 题正确中；其中部分查询直接提及 GAIA 或返回 GAIA 数据集/答案源。故 `48/53` 是公开联网*原始*成绩，`41` 仅是未被该启发式标记的正确题数，不能称为严格无污染成绩。没有删除这些题或事后改变评分器。
- **v8 设计与真实验证：** [火山引擎深度思考文档](https://docs.volcengine.com/docs/ark/deep-thinking?lang=zh)注明 `deepseek-v4-1-flash` 支持 `reasoning.effort=none` 关闭思考。先对 `7673d772` 做 `20261009-terminal-no-thinking-7673-v1` 单题实测：最终 `model.started` 确实记录 `reasoning_effort=none`，约 183 秒完成、0 超时，但回答“证据不足”，仍错。完整 v8 为 **43/53**，53 全部完成；重评分也为 43，0 差异；搜索污染启发式标记 8 题，其中 7 题正确。未标记正确题数为 36，低于 v7 的 41。它只改善了完成率，没有改善整体能力，因此撤回模型配置和运行时终局覆盖。v8 `manifest.json` SHA-256 `7e8d6773cbe1e1e2046df4da3ba13683bf2cea4aa2c2ad9b3d3408cd7860b26b`，`results.json` SHA-256 `fc4df9f373bed31d03ba311b3cf35572d9d415b90d6d20bb6bafc23ceaa43728`；53 个 manifest ID、结果、预测及事件库再次匹配。
- **最终代码状态：** 撤回 v8 实验性参数后重新计算执行源码指纹，与 v7 的 `3f5418fb59683ef0990e4ddeca6b466b1de5d4279c3c8c64d1377b0971189850` **完全一致**。因此 v7 是最终采纳代码的完整全量验证；v8 是保留现场的负面实验，不作为交付成绩。恢复后 44 项相关测试通过；v7 代码的完整回归曾为 `424 passed, 9 skipped`，受影响文件 Ruff 通过。大型 `runtime/loop.py` 的追加 Pyright 检查运行异常缓慢，手动中断，未虚报为通过；`domain/models.py`、`volcengine.py` 的定向 Pyright 为 0 error。

最终仍未解决：偶发长终局超时、复杂图片的精确抄录/棋局识别、多源事实冲突，以及公开验证集被搜索引擎索引后的污染问题。这些不足不能用针对标准答案的规则补丁掩盖。后续若要可靠衡量能力，应加入未公开且按能力类型分层的测试题，并独立评估网页来源污染与多次运行方差。

## 安全与归因边界

WSL 隔离器只在本机评测配置中启用；默认后端仍是 `local` 且照常审批。首次 Docker 故障中的 socket 未成功移动，也未清理 Docker 数据。OCR 是独立信号，不保证数学版面准确；计算库只读、断网，不等于模型必然建模正确。真实正确率只有全量单批次结束后才统计；暂停、超时、答错和工具故障分别列出。
