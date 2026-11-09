# 实际 API 收发观测实施记录

## 目标与边界

每次实际 HTTP API 请求单独记录，保留发送正文、响应正文、流式片段、状态、错误和时间。
记录位于 SDK HTTP 传输边界，因此包含 SDK 内部重试，而非仅记录 Runtime 的逻辑调用。
主模型、摘要、独立视觉/音频模型及使用受观测 HTTP 客户端的网络工具使用同一机制。
不记录 Authorization、Cookie、Set-Cookie 等认证值；配置的密钥及本次认证凭据被用于写入前脱敏。
这是应用层 HTTP 事实，不是 TCP/TLS 抓包，也不证明远端收到/处理了全部请求。

## 实施前现场

- Runtime 已保存转换前请求及归一化成功响应。
- DeepSeek 缓存的失败推理、SDK 内部重试、辅助模型完整收发未统一归档。
- RecentSpan 只保留内存窗口；GAIA 独立数据库不自动出现在默认工作台。
- 工作区已有大量未提交修改；本次只增量修改，不回滚已有工作，不推送。

## 方案

- 独立持久化收发库，记录不进入模型历史，不改变模型提示词或工具结果交付协议。
- 实际请求逐个分配 exchange ID；关联 conversation/run/model call/tool call、用途及网关尝试。
- 请求落盘后发送，响应流在交给 SDK 前留存；异常、取消、提前关闭分别记录，不伪装成功。
- 内容分块读取和下载；页面不自动加载全部大正文，不静默截断归档。
- 归档故障须显式报告，不诱导重放已经发生的外部动作。
- 历史缺失数据不能事后补造；新机制仅保证启用后的覆盖范围。

## 过程

1. 2026-10-17：只读审计现有 Runtime、Gateway、Provider、辅助模型及工作台。
2. 核对官方 OpenAI Python 文档与本机 SDK：本机 OpenAI 2.54.0/HTTPX 0.28.1；Ark 同步和异步客户端均支持自定义 HTTP 客户端。不升级已验证 SDK。
3. 开始实现持久化传输记录、关联与工作台。
4. 新增 `observability/api_capture.py`：SQLite 收发日志、正文分块、内容哈希、关联上下文、凭据脱敏。
5. 新增 `observability/http_capture.py`：同步/异步 HTTPX 传输留存；保留原 SDK、代理、TLS、连接池与重试行为。
6. 组合根为 OpenAI/DeepSeek/Ark/Anthropic/兼容 Provider 及辅助视觉/音频 SDK 装配受观测客户端；Runtime 仅绑定关联上下文。摘要输出上限重试及工具重试标明各自尝试。
7. Exa 搜索/内容、HTTP 网页获取/下载、Arquivo 和基于 HTTP 网页客户端的 SearXNG 同样接入。不是对浏览器、DDGS 或任意子进程做全机抓包；这些第三方内部网络不声称已逐请求捕获。
8. 工作台增加“实际 API 收发记录”，既可按当前会话过滤，也可查看所有会话/评测。正文按字节分页、保留精确字节 Base64 和接收时间，完整内容可下载。大正文在 SQLite 内切片，不把整份大结果反复加载到页面。
9. 查询/下载继承既有 Bearer 认证，设置 no-store/nosniff；历史未采集数据不补造。测试归档隔离到临时目录，避免污染真实资产。

## 使用方式

正常通过组合根启动的新 Agent 运行会自动记录，不需要模型主动调用工具。
默认库：`C:/Users/iqiyi-zhangyao/.my-agent/api-exchanges/exchanges.sqlite3`。
工作台“实际 API 收发记录”中点击“加载 / 刷新 API 记录”，选择请求或返回正文。
“查看所有会话与评测任务”可访问独立评测数据库产生的收发，不需要迁移原始事件库。

- `GET /v1/api-exchanges?conversation_id=...&after=0&limit=100`：按稳定位置分页的元信息。
- `GET /v1/api-exchanges/{id}/body?direction=response&offset_bytes=0&limit_bytes=65536`：正文分段及续读位置。
- `GET /v1/api-exchanges/{id}/content?direction=response`：下载请求时已保存正文的快照，保留字节，不执行 HTML。

每条记录包含实际 URL（凭据除外）、HTTP 方法/头/状态、开始/响应开始/结束时间、请求与返回正文、
conversation/run/model/tool 关联、Gateway/SDK/摘要/工具重试信息、保存字节数及 SHA-256。
SDK 重试计数若由 SDK 放在请求头中，原样保留在非敏感请求头里；不猜测未提供的供应商行为。
图片/音频的实际发送 Base64 也在实际请求正文中，因此不依赖原工作区文件继续存在。

## 遇到的问题、原因与处理

| 问题现象 | 原因 | 处理及证据 |
|---|---|---|
| 初次端到端测试没有 API 记录 | 测试模型的默认 16K 窗口放不下完整工具目录，发送前就预算失败 | 为该测试声明 64K 窗口；不改生产阈值。`api-capture-targeted-v1.xml` 保留失败 |
| 一次 Mock 测试实际变成 DNS 失败 | 测试替换了 HTTPX 导出的构造名，但客户端模块已有内部绑定 | 改为在 Provider 客户端装配处注入 MockTransport；真实网络失败也逐次留存。`targeted-v3.xml` 保留 |
| UI 测试出现两个同名按钮 | 新测试未清理上一次 React 渲染 | 增加测试 teardown，不修改产品行为；前端最终 23 项通过 |
| 真实页面里 `parallel_tool_calls:true` 被替换成 `[REDACTED]` | CORS 的 `Access-Control-Allow-Credentials:true` 误入凭据分类，污染正文过滤 | 排除 CORS 配置事实，新增普通头/布尔值逐字节不变测试。两条早期真实记录标记 invalidated，正文和原结果保留，详见对应 `review.json` |
| 初次完整回归的密钥扫描失败 | 测试假凭据用了符合扫描规则的 `sk-` 前缀 | 改为明显的测试标记，不放宽扫描、不忽略测试目录；首轮 1106 passed/1 failed/9 skipped |
| 开发中静态类型检查失败 | 可选 SDK 参数的字典展开推断过宽，以及验证脚本空列表类型未声明 | 使用明确的 http_client 参数和显式列表类型；最终 Pyright 0 errors，不通过忽略规则绕过 |
| 每个片段强制物理刷盘开销偏高 | FULL 同步屏障逐片执行 | 每片仍独立提交 WAL，周期与结束边界同步；1000 片实测由均值 2.05 ms 降到 0.157 ms，保存正文哈希不变 |

## 完整性与安全边界

- 已收到的正文在交给 SDK 前提交 SQLite，不依赖最终成功才保存；SDK 缓冲推理不会影响这一层记录。
- `completed` 表示 HTTP 实体读到末尾，不等于答案正确；HTTP 400/500、模型 incomplete/failed 的原始响应仍保留。
- `send_failed`、`read_failed`、`cancelled`、`closed_early` 与未结束的 `started` 不伪装成功。HTTP 200 也可能中途断流。
- 过滤配置凭据、实际认证头/查询中的凭据、Cookie、明确 JSON 认证字段及常见编码的已知密钥回显。保存被剔除的头名称，不保存值；这不是对任意未知编码内容的通用 DLP 保证。
- 正文是敏感资产，仍需主机文件权限及既有 API 认证保护；不自动上传第三方，也不自动删除。
- 磁盘/数据库记录失败会报错并计数，页面不声称完整；观测故障不重放已经发生的外部动作。
- 每片提交可经受工作进程硬退出；为效率使用 WAL NORMAL、约 250 ms 活动周期及请求/响应结束边界同步。不能承诺断电/OS 崩溃零字节损失；凭据字段名/密钥前缀的少量安全缓冲在硬杀时也可能尚未提交，此时记录保持未完成状态。
- 不采集 TCP/TLS 数据包，不声称知道服务端未返回的内部推理、失败用量或是否已执行远端副作用。
- 没有修改系统提示词、模型超时/轮次限制、工具交付协议或原 GAIA 判分；没有 push。

## 验证记录

| 验证 | 结果/现场 |
|---|---|
| 原有相关回归 | 初次 61 项通过（Provider/设置/Gateway/API） |
| 新增专项 | 修复 CORS 误脱敏后 20 项通过，涵盖 SDK 重试、流式中断/取消、失败推理、摘要增限重试、Ark 图片/音频实际 SDK、密钥回显、重启、跨库展示、权限、分页/下载和原正文不变 |
| 前端 | 8 个测试文件、23 项通过；生产构建通过，已更新打包页面 |
| 真实 DeepSeek | 修正后流式请求得到 OBSERVABILITY_OK，25 tokens；SSE JSON 全部可解析、实际 model 为 deepseek-flash、认证值不入库、重开后记录保留。最初两次有误脱敏，不算最终验收 |
| 进程硬退出 | 终止自建测试工作进程后，已提交正文可恢复；状态仍为 started、response_complete=false，未伪造结束 |
| 记录开销 | 1000 个合成 SSE 片段、68KB，最终约 0.164 秒；正文 SHA-256 与源数据一致。仅代表本机微基准，不是网络性能承诺 |
| 本机页面 | 已通过浏览器实际打开请求及原始 SSE 返回；原 true 字段保持，截图见下 |
| 全量最终回归 | **1108 passed、9 skipped、0 failed**，385.15 秒；不是重跑 GAIA 云模型评测 |
| 静态检查 | Ruff 全部通过；Pyright 0 errors/0 warnings；git diff --check 通过（Git 有既存 LF/CRLF 提醒，不是空白错误） |

验证产物（均位于 `D:/my-agent/workspace/`，不自动公开上传）：

- `api-capture-targeted-final-v2.xml`：20 项专项。
- `api-capture-full-regression-20261017.xml`：首轮全量，包含假凭据扫描失败现场。
- `api-capture-full-regression-final-20261017.xml`：最终全量。
- `api-capture-real-stream-final-20261017/result.json` 与 `verifier.py`：修正后真实流式现场；另有最终存储策略验证批次 `api-capture-real-stream-final-v2-20261017/`。
- `api-capture-real-smoke-20261017/review.json`、`api-capture-real-stream-20261017/review.json`：保留的前期误脱敏问题。
- `api-capture-worker-crash-20261017/`：硬退出与恢复的原库、WAL 及结果。
- `api-capture-journal-cost-20261017/` 与 `api-capture-journal-cost-final-20261017/`：前后开销实测。

最终真实请求：exchange `c6ea00f8-db9f-44e8-8f0c-5caa78de3f1c`，发送 267 字节、接收并保存 5522 字节 SSE；
25 tokens，记录故障 0，重开库可读取，完整 SSE 可解析。工作台读取的是持久化事实，不是模拟截图。

验收使用独立本机临时服务，不替换正在使用的服务。已有长期运行进程需重启后加载新后端；正常新启动运行自动生效。

![实际返回正文验收](../../workspace/api-capture-ui-20261017/workbench-response-final.jpg)

## 参考

- [官方 SDK 自定义 HTTP 客户端与重试](https://developers.openai.com/api/reference/python)
