# 当工具只交付一部分结果，模型还可以追查吗？

2026 年 12 月 17 日 · [返回前一轮研究](../README.md) · [可读的实验输出](results.json) · [源码版本和文件指纹](pins.json)

## 判断

两类现象都存在。第一类把不同原因压成同一句报错，第二类在工具交付前裁掉了已经拿到的内容。它们都可能导致任务答案不同的输入，在模型那里变成相同的证据。缩短首屏、保留原件并允许按需查看，影响不同。本报告只判断被测调用是否提供完整证据或恢复入口。没有把其他渠道可能保存的日志算作模型可用的恢复路径。

## 一、同一个状态码，应该采取相反的措施

- **S1 · smolagents。** 对同一地址，两次模拟的 HTTP 400 响应分别说明未提供凭据、凭据过期。调用固定版本的 [VisitWebpageTool](https://github.com/huggingface/smolagents/blob/7393bed0cc26469a4308cc85a3f2fd234ac4abe3/src/smolagents/default_tools.py#L491-L544)，两次返回相同的请求错误字符串。状态码和地址仍在，模型无法从中区分两个原因。工具先调用 `raise_for_status()`，没有把这两个错误正文交付给模型。
- **S3 · smolagents。** [GoogleSearchTool](https://github.com/huggingface/smolagents/blob/7393bed0cc26469a4308cc85a3f2fd234ac4abe3/src/smolagents/default_tools.py#L190-L226) 收到 HTTP 200，但响应中没有预期的搜索结果字段。模拟配额耗尽、参数错误、空对象三种输入，均被解释成无搜索结果，并建议放宽查询。这里的 HTTP 200 加业务错误是构造的协议输入，未断言某家搜索服务当前必然这样返回。
- **G4 · Gemini CLI。** [备用抓取](https://github.com/google-gemini/gemini-cli/blob/34a994f4e4b4017ff3682df2a6da949073b3cbea/packages/core/src/tools/web-fetch.ts#L293-L334) 遇到非成功状态先抛出包含状态码和状态文本的异常，[汇总逻辑](https://github.com/google-gemini/gemini-cli/blob/34a994f4e4b4017ff3682df2a6da949073b3cbea/packages/core/src/tools/web-fetch.ts#L401-L425)沿用其消息。同样的两条 400 在此处无法区分。作为反向验证，[直接抓取](https://github.com/google-gemini/gemini-cli/blob/34a994f4e4b4017ff3682df2a6da949073b3cbea/packages/core/src/tools/web-fetch.ts#L664-L694) 会保留这两个短响应。上下文管理关闭时，直接抓取对错误正文保留前 10,000 个 UTF-16 代码单元。把不同错误码放到 10,100 个 ASCII 字符之后，两者又变得相同。开启上下文管理后，这个分支不再截短。
- **历史对照。** [OpenCode #45929](https://github.com/anomalyco/opencode/issues/45929) 曾报告超时和 HTTP 失败都变成同样的提示。维护者说明会话层现已展开底层错误，[上游测试](https://github.com/anomalyco/opencode/blob/99d7f455f2bfc6a0223799eecedcba3d37be77a7/packages/core/test/tool-webfetch.test.ts#L707-L738)也核对了状态或超时原因。只凭工具层一行通用错误消息不能判定模型收不到原因。更具体的状态与完整业务正文仍是两个问题。

## 二、不同的尾部，模型看到相同的结果

| 检查 | 固定输入与源码 | 输出与边界 |
|---|---|---|
| S2 | [smolagents 网页读取](https://github.com/huggingface/smolagents/blob/7393bed0cc26469a4308cc85a3f2fd234ac4abe3/src/smolagents/default_tools.py#L504-L544)。前 40,100 个字符相同，最后条款分别为 71 和 72 | 默认只保留转换后前 40,000 字符并显示省略提示。两份输出相同。上限可以调，工具这次返回没有全文入口 |
| G5 | [Gemini CLI 文本直接抓取](https://github.com/google-gemini/gemini-cli/blob/34a994f4e4b4017ff3682df2a6da949073b3cbea/packages/core/src/tools/web-fetch.ts#L696-L710)。250,115 个 ASCII 字符，末尾有标记 | 关闭上下文管理时，[截取函数](https://github.com/google-gemini/gemini-cli/blob/34a994f4e4b4017ff3682df2a6da949073b3cbea/packages/core/src/utils/textUtils.ts#L99-L137) 取前 250,000 个字符并附提示，标记消失。开启后，同一分支保留标记。未测试后续上下文管理策略 |
| P4 | [OpenCode 的 Markdown 转换器](https://github.com/anomalyco/opencode/blob/99d7f455f2bfc6a0223799eecedcba3d37be77a7/packages/core/src/tool/html-markdown.ts#L50-L100)。输入为 5,200,039 字节的 HTML 代码块，小于 5 MiB 的响应上限 | 转换后 5,177,342 字节，末尾标记消失，未出现截断提示。[网页工具](https://github.com/anomalyco/opencode/blob/99d7f455f2bfc6a0223799eecedcba3d37be77a7/packages/core/src/tool/plugin/webfetch.ts#L174-L187) 将转换后的字符串向下交付。之后即使保存这份字符串，也无法从中还原已丢掉的内容。可另选 HTML 模式重抓 |

**真实报告。** [OpenClaw #212750](https://github.com/openclaw/openclaw/issues/212750) 报告了一个展示预算影响保存文件的历史案例。复现者使用模拟供应商响应，提取文本原长 152,281 字符，保存文件只含开头，无法补读到 PDF 最后一页。该问题已关闭。它和下载时因源文件过大而拒绝请求是两种机制。

## 三、本项目对照

使用本项目的 [WebFetchTool](../../../../src/my_agent/tools/builtin/web.py#L94-L135)、运行循环、结果存储和搜索工具，配合 HTTP 模拟传输和脚本化模型进行四次检查。每次只发起一次模拟请求。

| 模拟响应 | 下一轮模型请求里有目标信息 | 测试程序按原调用引用调用搜索工具可找到 |
|---|---|---|
| HTTP 400，凭据缺失 | 有 | 有 |
| HTTP 400，凭据过期 | 有 | 有 |
| HTTP 400，250,111 字符，诊断码在最后 | 无 | 有 |
| HTTP 200，250,115 字符，条款标记在最后 | 无 | 有 |

这证明已采集的响应可以在同一运行中按引用检索。没有验证模型会主动查找。系统只保证本次已捕获、允许保留且成功保存的部分。源站截断、下载上限、脱敏、权限和其他工具有自己的限制。比如[通用异常处理](../../../../src/my_agent/tools/executor.py#L380-L410)会有意隐藏未知异常的内部信息。本项目也曾[把具体的网页抓取超时压缩成笼统失败](../../../development/tool-error-original-feedback-2026-10-13.md)。

## 四、其他处理规则的补充反例

这些反例帮助区分“模型缺少证据”和“框架代替模型作出了任务判断”。编号对应原始输出。

| 组件 | 验证过的具体行为 | 边界 |
|---|---|---|
| Gemini CLI G1 | [HTML 转文本](https://github.com/google-gemini/gemini-cli/blob/34a994f4e4b4017ff3682df2a6da949073b3cbea/packages/core/src/tools/web-fetch.ts#L712-L730) 时，价格 12、席位 3 和价格 1、席位 23 两表均变成 `PlanPriceSeatsA123` | 两条转换路径都复现，见 [#29360](https://github.com/google-gemini/gemini-cli/issues/29360) |
| Gemini CLI G2 | [备用转换](https://github.com/google-gemini/gemini-cli/blob/34a994f4e4b4017ff3682df2a6da949073b3cbea/packages/core/src/tools/web-fetch.ts#L338-L346) 将两个同名下载链接的不同目标省去 | 直接抓取保留这两个目标 |
| Gemini CLI G3 | [去重逻辑](https://github.com/google-gemini/gemini-cli/blob/34a994f4e4b4017ff3682df2a6da949073b3cbea/packages/core/src/tools/web-fetch.ts#L363-L391)将 `/help` 与 `/help/` 合成一个地址 | 仅验证授权列表。若任务正是核对两个地址差异，不能依赖该列表 |
| OpenCode P1 | [默认 Markdown](https://github.com/anomalyco/opencode/blob/99d7f455f2bfc6a0223799eecedcba3d37be77a7/packages/core/src/tool/html-markdown.ts#L1-L8) 省略网页中标注规范网址的 link 标签，两个不同的规范网址只剩相同正文 | 可改用 HTML |
| OpenCode P2 | [编辑匹配](https://github.com/anomalyco/opencode/blob/99d7f455f2bfc6a0223799eecedcba3d37be77a7/packages/core/src/tool/plugin/edit.ts#L176-L204) 找不到 ASCII 短横线的商品编码时，可以匹配排版短横线的编码，生成修改预览 | 另有精确匹配时优先精确项。没有实际写盘，也没有绕过审核 |
| OpenCode P3 | [备用路径](https://github.com/anomalyco/opencode/blob/99d7f455f2bfc6a0223799eecedcba3d37be77a7/packages/core/src/tool/plugin/read.ts#L207-L216) 对空格和不换行空格做归一化。找不到精确文件时，唯一近似文件被选作候选 | 实际还会单独授权并显示实际路径，多个候选时不选 |
| Aider A1 | [编辑预演](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/editblock_coder.py#L41-L76) 中，指定 draft.ini 里没有旧价格，另一份已加入对话的 live.ini 匹配，预演改选后者 | 真实流程还有 [权限准备步骤](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L2296-L2304)。实验仅运行预演。类似用户报告见 [#3257](https://github.com/Aider-AI/aider/issues/3257)，未据此推断原报告的根因 |
| Aider A2 | [文件名推断](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/editblock_coder.py#L538-L600) 在候选只有 report_v1.csv 时，将 report_v2.csv 匹配到 v1 | 仅测试文件名推断函数 |
| Aider A3 | [文件提及检测](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L1714-L1782) 把 Makefile 编译命令中的路径识别为文件提及 | [#5706](https://github.com/Aider-AI/aider/issues/5706) 报告自动确认加文件后会在 [应用修改前返回](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L1560-L1585)。本地只验证检测步骤 |

## 复现

测试为选定源码函数和分支的离线对照，未启动外部 Agent 产品或请求在线模型。固定提交与 SHA-256 见 [pins.json](pins.json)。[Python 脚本](probe.py) 按固定行号提取上游工具方法，[Node 脚本](probe.mjs) 去除 TypeScript 类型，运行给定输入。外部网络、模型、授权和文件目录均按案例模拟。Aider 预演用临时文件。结果按 UTF-8 输出。

在本项目根目录使用已有 Python 环境和 Node 22.19。首次缺少依赖或源码时需要联网。之后可用缓存复测。

```powershell
$cache = 'workspace/agent-evidence-20261217'
New-Item -ItemType Directory -Force -Path $cache | Out-Null
uv pip install --target "$cache/probe-deps" --only-binary=:all: markdownify==1.2.4 requests==2.34.2
npm.cmd install --prefix $cache --ignore-scripts --no-audit --no-fund html-to-text@9.0.5 htmlparser2@8.0.2
.\.venv\Scripts\python.exe -X utf8 docs/research/agent-decisions-2026-12-17/other-agents/probe.py
```
