# 用 Phoenix 查看本机 Agent

先在一个终端启动观测服务，按 Ctrl+C 停止。首次运行需要联网下载独立的 Phoenix 环境。

```powershell
uv run my-agent observe
```

等 [本机页面](http://127.0.0.1:6006) 可用后，在另一个终端启动 TUI、CLI 或 API。
例如用离线模型验证一次工具调用。

```powershell
uv run my-agent run "/echo hello" --provider demo
```

在 `my-agent` 项目中打开 Traces。展开 `agent.run`，查看模型调用、上下文选择、
工具、权限和沙箱。通过 `session.id` 关联同一会话，通过 `agent.run.id` 回查原始事件。
一次暂停和恢复可能产生多个 Trace。常规存储和投影操作仅在出错时导出。
用量来自 Provider 返回的 Token，费用依赖定价配置。项目原有评测仍由评测脚本执行。

## 本地配置

- 启动器使用独立的 uvx 环境，固定服务端版本，默认 SQLite 数据目录为 `~/.phoenix/`。
  它绑定回环地址，关闭 Phoenix 使用遥测和 MCP 服务。此界面独立于 Agent API 的鉴权，
  同机其他进程也可能访问。启动器忽略外部 `PHOENIX_*` 配置。
- Agent 默认异步发送 OTLP/HTTP 到 `127.0.0.1:6006/v1/traces`，不使用代理或跟随重定向。
  端口冲突时在两个终端设置相同的 `MY_AGENT_PHOENIX_PORT`，或者在
  `~/.my-agent/settings.json` 设置 `phoenix_port`。只使用可信的本机接收服务。
- 设置 `MY_AGENT_PHOENIX_ENABLED=false` 或 `"phoenix_enabled": false` 关闭实时导出。
  变更配置后重启 Agent。服务不可用或队列已满时可能丢失 Span，AgentEvent 仍正常保存。
- 默认仅传白名单元数据，包括关联 ID、耗时、模型、工具名、用量及错误类型。
  Phoenix 不参与会话恢复。

## 查看模型和工具正文

在 `~/.my-agent/settings.json` 中增加 `"phoenix_capture_content": true`，或在启动 Agent
的终端设置 `$env:MY_AGENT_PHOENIX_CAPTURE_CONTENT="true"`。重启已有的 TUI 或 API 进程。
在 `my-agent` 项目的 Traces 中选择调用，打开 **Input** 和 **Output**。

| 调用 | Input | Output |
| --- | --- | --- |
| `agent.model.generate` | Runtime 发给 Provider 的请求，含指令、消息、工具定义和参数 | 聚合后的模型响应，含回答、工具调用和用量，或已记录的错误 |
| `agent.tool.execute` | 实际工具参数 | 工具返回的文本、JSON 或失败信息 |

按逻辑调用展示，流式响应在结束后查看。底层 HTTP 重试、厂商转换和原始流分片仍由 API 收发档案记录。
正文不会套用普通属性的 256 字符上限。若工具自身返回截断记录，Phoenix 展示同一份记录。
网络中断、进程退出或模型未完成时可能没有输出。

开启后正文保存在本机 Phoenix SQLite 中。采集器过滤配置中的密钥和常见凭据字段，
自由文本、文件内容和其他隐私数据仍可能被保存。同机能访问此服务的用户也能看到这些内容。
设为 `false` 并重启 Agent 可停止采集，已保存的内容不会随之删除。

## 查看模型 HTTP 收发和重试

在已启用正文采集的基础上，增加 `"phoenix_capture_http": true` 或设置
`MY_AGENT_PHOENIX_CAPTURE_HTTP=true`。重启 Agent 后，展开 `agent.model.generate`，
点击 `agent.model.http`。每次经过 HTTP 采集器的实际请求占一个子节点。
只读本机收发档案，不重放请求，不另计 Token。离线 demo、工具联网和未发出请求的错误不会生成此节点。

| 位置 | 内容 |
| --- | --- |
| Input / Output | 实际请求体和响应体。流式响应保留收到的 SSE 文本、换行和结束标记 |
| `http.attempt` | 同一模型调用中按发出顺序编号，首次为 1 |
| `http.gateway_attempt` / `http.sdk_retry_count` | 网关尝试序号和 SDK 请求头提供的重试次数。缺失时不推测 |
| `http.request.method` / `url.full` | 请求方法和脱敏 URL |
| `http.request.headers` / `http.response.headers` | 归档的请求头和响应头，过滤认证信息 |
| `http.response.status_code` / `http.state` | 服务端状态码和实际收发状态。HTTP 200 也可能在读取时中断 |
| `http.response.complete` / `http.error` | 是否完整收到响应，以及采集到的错误 |
| `http.exchange_id` | 原始档案 ID，可通过 Runtime API 查询本地档案 |

显示的是 HTTP 客户端采集的实体内容，响应已经解压，保留流式事件顺序，不保留 TCP 分包和压缩字节。
无法按 UTF-8 解码时用 Base64 并标注编码。中断时仅显示已收到的部分。此选项会额外占用磁盘，
正文可能包含文件、图片和私人对话。若只需要逻辑调用，可单独关闭 `phoenix_capture_http`。

### 补录已有关联的 HTTP 尝试

启动 Phoenix 后，在仓库根目录执行。脚本按运行 ID 和模型调用 ID 匹配
`my-agent` 与 `my-agent-history` 里的已有模型节点。未匹配的收发留在本机档案。
补录由 `--send` 单独授权，与实时开关无关。已导入的节点使用稳定 ID，重复执行不会新增副本。

```powershell
uv run python scripts/phoenix_http.py
uv run python scripts/phoenix_http.py --send
uv run python scripts/phoenix_http.py --verify
```

Phoenix 后台完成入库后再验证。验证命令通过本机 API 回读，核对父节点、请求体、响应体、
头部、状态和重试序号。未完成归档、Phoenix 离线或采集失败时，部分记录可能缺失。
输出中的 `verified` 表示回读结果与当前导出逐项匹配。`redaction_difference` 表示旧正文需要
再经过当前脱敏规则才能匹配，旧副本可能仍含敏感值。验证不会覆盖旧记录。
若有 `missing` 或 `mismatched`，请检查服务状态与原始档案。

## 历史数据

旧工作台的内存 Span 在退出时丢失。以下脚本以只读模式打开本地 SQLite 事件库，
按关联 ID 配对起止事件。默认仅统计，不创建项目，也不调用模型或工具。

```powershell
uv run python scripts/phoenix_history.py
uv run python scripts/phoenix_history.py --db .my-agent/events.db
```

确认预览结果后，加 `--send` 将选定库的历史摘要写入运行中的 Phoenix。

```powershell
uv run python scripts/phoenix_history.py --send
```

打开 `my-agent-history`，时间范围选到原运行日期。接收后可能还需等待后台入库。
跨批次重复发送相同事件使用相同 ID。选择 `--db` 时可指定单个兼容的 GAIA 事件库，
不会扫描所有评测目录。脚本读取整个所选库，包括已实时采集的运行，历史项目与实时项目分开统计。

历史摘要带有 `my_agent.reconstructed=true`，会话 ID 带 `history:` 前缀，原 ID 保存在
`agent.conversation.id`。仅包含已结束的运行以及能配对的轮次、
模型和工具调用。所有子项直接挂在运行下。时间取自事件时间戳，运行耗时可能包含人工审批。
缺少终态的运行记为 `incomplete_runs`，未能配对的起止事件记为 `unpaired_events`。
历史摘要无法还原精确的父子关系、阶段延迟、完整内容或评测分数。

### 为已迁移的调用补录可恢复正文

单独执行以下命令。预览按所选事件库统计，发送时只匹配 Phoenix 历史项目中已有的调用。

```powershell
uv run python scripts/phoenix_history.py --backfill-content
uv run python scripts/phoenix_history.py --backfill-content --send
```

在 `my-agent-history` 展开旧调用，选择 `agent.model.io` 或 `agent.tool.io` 查看正文。
Phoenix 会忽略重复的 Span ID，所以补录使用固定 ID 的子节点，保留已有调用和 Token 统计。
旧版本没有保存请求快照的模型调用会带有 `my_agent.input_missing=true`，只显示已保存的输出或错误。
补录命令独立于实时采集开关。它只读原库，跳过受限事件，不会重新运行模型和工具。

## 查原始记录

- `uv run my-agent timeline <conversation-id>` 可列出会话事件序列。
- 启动 `uv run my-agent serve` 后，使用 [API 文档](http://127.0.0.1:8000/docs)
  访问 `/v1/conversations/{conversation_id}/timeline`、`/v1/api-exchanges`、
  `/v1/gaia/attempts` 和产物接口。原始记录可能包含敏感信息。
- 自研 React 前端、静态资源、进程内 Span 缓存和 `/v1/observability` 已移除。
  Runtime 事件库和 API 收发档案独立保留。
