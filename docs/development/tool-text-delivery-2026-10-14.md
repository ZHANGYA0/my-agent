# 工具结果直接文本交付：修改与验证记录

日期：2026-10-14。

## 1. 问题现象

原始 HTML 已完整保存，但交付模型时再次放入 JSON 的 `content` 字符串，
真实换行和引号变成 `\n`、`\"`。内容并未丢失，却增加了阅读、复制搜索词的负担。
这不是“JSON 传输协议”的问题，而是模型阅读的正文额外序列化了一层。

票房案例还有一个已确认的问题：从工具结果视图第 200 行读 60 行时，
只返回第 200～216 行的 1,099 字符。第 217 行有约 11.6 万字符，
分页器为了整行对齐，把预算内本已选中的长行前缀丢回去了。

## 2. 原因与解决方案

| 原因 | 本次修改 |
| --- | --- |
| 存储格式与模型阅读格式共用 JSON 字符串 | 只修改模型交付副本，事件、工具输出 schema、完整结果存储保持结构化 |
| 正文额外转义 | `tool-text-v1`：英文元信息头部＋保持真实换行的原文内容块 |
| 搜索片段、错误正文也在字符串内 | 同样拆出文本块，不改变搜索范围或错误语义 |
| 整行对齐导致预算浪费 | 保留已计算的预算内字符前缀，通过半行标志和精确游标续读 |
| 新格式可能影响已有 JSON 消费者 | 图片 adapter、图片预算、清理占位和诊断消费者兼容新展示与历史 JSON |
| 摘要输入又把工具正文编码为 JSON 字符串 | 摘要传输也保留直接文本，不改变摘要输出 schema |

没有默认 HTML 转 text、HTML 美化或新增源码换行；原文长行仍然存在。
未知元信息仍完整保存在原始结果中，并随正常展示保留；超过预算的部分通过同一引用续读。
小型无正文结构化结果保留原 JSON 格式，普通纯文本保持原样。

## 3. 格式与边界

元信息可以采用 JSON，但正文不再是其中的转义字符串。
头部保留原字段结构，并用内容块编号说明正文所在位置；块描述含字段路径和字符长度。
程序按长度还原，不能通过寻找正文里的第一个“结束标记”猜边界。
这让原文中出现 `[Content End: 1]` 等字符时仍可完整保留。

总预算按最终展示文本计数，包含头部、全部内容块和英文工具数据边界提示。
没有给元信息另开不受限制的通道，也不会对有界分页结果再截断一次。
展示标记仅用于排版，不授予权限、不改变来源信任等级；审批逻辑保持原样。

实现入口：

- `src/my_agent/context/tool_text.py`：正文与元信息分离、诊断还原。
- `src/my_agent/context/tool_delivery.py`：模型请求副本的统一交付。
- `src/my_agent/tools/result_paging.py`：最终展示预算和精确字符续读。

## 4. 可核验现场

使用此前已经保存的票房网页，未重新抓取，未调用 LLM，未发送标准答案。
原始现场文件：

`workspace/public-benchmarks/gaia/20261014-boxoffice-raw-html-flash-v1/tool-evidence/worldwide.tool-result.json`

原始完整结果 SHA-256：

`2fad28fdaf64ae6631dbb045e18b423124c871b12316e100ce17b8cc9b59004a`

同一个 `start_line=200, limit=60` 范围，现在交付 **27,622 字符**，
覆盖第 200～217 行，并明确 `partial_end_line=true`。
旧现场为 **1,099 字符**，覆盖第 200～216 行。
原始快照未修改，完整分页恢复与原视图逐字符相同，共 10 页。

新模型可见现场与报告：

- `workspace/tool-text-delivery-20261014-boxoffice-final/initial-model-visible.txt`
- `workspace/tool-text-delivery-20261014-boxoffice-final/table-read-model-visible.txt`
- `workspace/tool-text-delivery-20261014-boxoffice-final/search-model-visible.txt`
- `workspace/tool-text-delivery-20261014-boxoffice-final/recovered-view.txt`
- `workspace/tool-text-delivery-20261014-boxoffice-final/report.json`

复现命令：

```powershell
.venv/Scripts/python.exe scripts/verify_tool_text_delivery.py --snapshot workspace/public-benchmarks/gaia/20261014-boxoffice-raw-html-flash-v1/tool-evidence/worldwide.tool-result.json --output-directory workspace/tool-text-delivery-replay-new
```

输出目录必须为新目录，不覆盖既有现场。

## 5. 验证过程

1. 首轮相关测试：72 通过，26 失败。失败主要是旧测试／模拟模型仍假定交付正文为 JSON，
   另有新清理占位的展示开销使固定预算测试提前清理。保留失败报告，不隐藏失败过程。
2. 调整实际模型输入的消费者，保留原事件 JSON 读取契约，重新校验图片输入与恢复。
   第二轮相关测试：**98 通过**。
3. 新增独立展示测试：**16 通过**。覆盖真实换行、CRLF、引号、反斜杠、Unicode、
   未知元信息、嵌套搜索／错误片段、伪结束标记、最终预算、长行续读和摘要正文。
4. 真实执行器、存储与分页链路：**7 组通过**（6 组合成数据＋1 组保存的票房网页），
   全文恢复无丢失或重复、游标不循环、搜索正确、有界输出不套娃。
5. 第一次全量测试：986 通过、7 失败、9 跳过，295.78 秒。确认并处理：
   小型无正文 JSON 不应改变格式；1KiB 预算必须仍能交付精确恢复提示；
   旧测试中的 JSON 交付假设需要更新。HTTP 请求体仍按原 JSON 协议解析，
   预算测试使用真实工具的字节上限和调用 ID，而非不同的默认值。
6. 失败项复核过程保留两份报告：第一轮 67 通过、3 失败，涉及测试中的缺失导入与
   不一致的预算参数；第二轮 60 通过、1 失败，为新增测试漏填必需的 `input_schema`。
   均已修正，未改变真实业务数据或评测标准答案。
7. 最终相关回归：**89 通过**，包括新展示、工具数据边界、审批、上下文清理、
   文档图片、火山引擎 Provider、Exa 完整保存等测试。新增展示专门测试最终为 **18 项**。
8. 最终工作区全量测试：**999 通过、9 跳过、0 失败**，313.25 秒。
   修改涉及的生产代码、验证脚本和测试 Ruff 检查通过；修改涉及的生产代码和脚本
   Pyright 为 **0 errors / 0 warnings**。Git 空白检查通过。
   未用跳过或改标准答案的方式隐藏本次失败项。
9. 最终代码上的保存网页重放与 7 组分页验收再次通过，结果与上述现场一致。

报告：

- `workspace/tool-text-first-targeted.xml`
- `workspace/tool-text-second-targeted.xml`
- `workspace/tool-text-delivery-20261014-paging/report.json`
- `workspace/tool-text-full-regression-v1.xml`
- `workspace/tool-text-failure-recheck.xml`
- `workspace/tool-text-failure-recheck-v2.xml`
- `workspace/tool-text-final-targeted.xml`
- `workspace/tool-text-full-regression-final.xml`
- `workspace/tool-text-delivery-20261014-paging-final/report.json`

## 6. 结论边界

本次验证的是工具交付、预算、图片兼容与恢复机制，不是模型是否一定选择正确读取范围。
没有重跑 GAIA 解题，不声称票房答案或整体正确率已提升。
工作区已有其他任务的修改，本轮未回滚，也未提交或推送。
