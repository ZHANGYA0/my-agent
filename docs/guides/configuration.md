# 配置说明

持久配置放在用户目录 `~/.my-agent/settings.json`（Windows 为 `%USERPROFILE%\.my-agent\settings.json`）。所有工作区共用这一份配置，也共用同一份会话库 `~/.my-agent/events.db`。工程目录里的 `.env` 不会被读取。

进程环境变量仍使用 `MY_AGENT_` 前缀，并覆盖 JSON 中的同名字段。命令行 `--provider`、`--model` 和 `--workspace` 只影响当次启动。JSON 键是去掉前缀后的字段名，例如 `provider`、`deepseek_api_key`。

```json
{
  "provider": "deepseek",
  "deepseek_api_key": "你的密钥"
}
```

工作区是启动时所在目录，也可以用 `--workspace` 或 `MY_AGENT_WORKSPACE` 指定。`settings.json` 中的 `workspace` 会被忽略，避免把每个工程钉死在同一个目录。工具读写边界仍然是当前工作区。产物、项目附件、浏览器临时文件和 TUI 输入历史继续留在 `<workspace>/.my-agent/`。

会话存在系统库 `~/.my-agent/events.db`，不在工作区目录里。`/resume` 和观测工作台默认列出全部会话，并标出各自所属目录。在另一个目录里继续同一条会话会被拒绝，避免工具写到错误的目录。新事件会记下工作区绝对路径供列表展示；这条路径不进入模型上下文。

下表的环境变量是可选覆盖。未设置时使用 JSON，JSON 也没有则使用默认值。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MY_AGENT_PROVIDER` | `demo` | `demo`、`openai`、`deepseek`、`anthropic` 或 `compatible` |
| `MY_AGENT_MODEL` | 按 Provider 决定 | 可选的模型覆盖值 |
| `MY_AGENT_DEEPSEEK_API_KEY` | 空 | DeepSeek 密钥。JSON 字段为 `deepseek_api_key` |
| `MY_AGENT_ANTHROPIC_API_KEY` | 空 | Anthropic 密钥。JSON 字段为 `anthropic_api_key` |
| `MY_AGENT_COMPATIBLE_BASE_URL` | 空 | `compatible` 的 OpenAI Chat Completions `/v1` 基地址；必须是无内嵌凭据的绝对 HTTP(S) URL |
| `MY_AGENT_COMPATIBLE_API_KEY` | 空 | compatible endpoint 可选密钥；无鉴权的本地服务可留空 |
| `MY_AGENT_DATABASE_URL` | `~/.my-agent/events.db` | SQLAlchemy 异步数据库 URL。默认和历史值 `sqlite+aiosqlite:///./my-agent.db` 都指向系统会话库；PostgreSQL 等显式 URL 保持不变。TUI 与 `serve` 共用 |
| `MY_AGENT_WORKSPACE` | 当前目录 | 当次启动的工具根目录。不写入 `settings.json` |
| `MY_AGENT_SANDBOX_BACKEND` | `local` | `local` 或 `container`；后者要求 Docker-compatible CLI |
| `MY_AGENT_SANDBOX_CONTAINER_IMAGE` | `python:3.13-alpine` | container backend 使用的固定镜像 |
| `MY_AGENT_SANDBOX_CONTAINER_RUNTIME` | `docker` | Docker-compatible CLI 名称或绝对路径 |
| `MY_AGENT_ALLOW_PRIVATE_NETWORK_TOOLS` | `false` | 是否允许 Web/浏览器访问回环或私网；启用代表部署方显式接受风险 |
| `MY_AGENT_NETWORK_ALLOWED_DOMAINS` | `[]` | Web/浏览器域名 JSON 白名单；支持精确域名与显式 `*.example.com`，空列表拒绝全部目标 |
| `MY_AGENT_WEB_SEARCH_ENDPOINT` | 空 | 可选 SearXNG JSON Search API 绝对 URL；配置后注册 `web_search`，endpoint 域名仍须进入网络白名单 |
| `MY_AGENT_BROWSER_EXECUTABLE` | 自动发现 | Chrome/Chromium/Edge 可执行文件；container 模式需显式配置镜像内路径 |
| `MY_AGENT_BROWSER_AUTOMATION_RUNTIME` | 本地自动发现 `node` | 交互式浏览器使用的 Node.js 22+ 可执行文件；container 模式必须显式配置镜像内路径 |
| `MY_AGENT_MCP_SERVERS` | `[]` | JSON 数组；预先配置 MCP server 名、executable、arguments、cwd、timeout 和协议版本 |
| `MY_AGENT_SECRET_DEFINITIONS` | `[]` | Secret reference JSON；每项含名称、SecretStr 值、允许工具和可选允许域名，明文不得进入 Prompt/事件 |
| `MY_AGENT_MAX_TURNS` | `12` | 一次 run 最多模型轮数 |
| `MY_AGENT_MAX_OUTPUT_TOKENS_PER_CALL` | 未设置 | 普通模型调用的输出上限；未设置时上下文预算按 4096 token 预留，不影响独立的摘要上限 |
| `MY_AGENT_INSTRUCTIONS` | 空 | 当次 Run 的附加指令；不是基础系统指令的覆盖开关 |
| `MY_AGENT_MODEL_MAX_ATTEMPTS` | `3` | 可恢复 Provider 错误的最大尝试次数 |
| `MY_AGENT_MODEL_TIMEOUT_SECONDS` | `60` | 单次 Provider 调用超时 |
| `MY_AGENT_MODEL_REQUESTS_PER_MINUTE` | `0` | 客户端每分钟限流；`0` 表示关闭 |
| `MY_AGENT_COMPACTION_ENABLED` | `true` | 是否启用自动上下文压缩 |
| `MY_AGENT_COMPACTION_MAX_OUTPUT_TOKENS` | `4096` | 摘要模型调用的独立输出上限，含模型推理 token；普通回答仍由 `MY_AGENT_MAX_OUTPUT_TOKENS_PER_CALL` 控制。摘要输入预算按此上限重新计算 |
| `MY_AGENT_COMPACTION_THRESHOLD_TOKENS` | `8000` | 触发压缩的估算 Token 阈值 |
| `MY_AGENT_COMPACTION_KEEP_RECENT_ITEMS` | `4` | 压缩时保留的最近对话项数 |
| `MY_AGENT_CONVERSATION_HISTORY_MAX_MESSAGES` | `20` | Follow-up 携带的最近先前用户/助手消息上限；`0` 表示不携带 |
| `MY_AGENT_TELEMETRY_ENVIRONMENT` | `local` | 本机 Trace 的环境资源标签 |
| `MY_AGENT_TELEMETRY_SAMPLE_RATIO` | `1.0` | 本机 Span 采样比例，范围 `0..1` |
| `MY_AGENT_TELEMETRY_AUDIT_CONSOLE_ENABLED` | `false` | 是否向当前控制台输出脱敏事件信封审计 |
| `MY_AGENT_AUTO_APPROVE_WORKSPACE_WRITES` | `true` | 是否自动允许 R1 工作区写入 |
| `OPENAI_API_KEY` | 空 | 仅 OpenAI Provider 使用 |

## Agent 指令

Agent 使用四层指令，装配顺序固定：

1. 随代码发布的版本化基础指令 `src/my_agent/prompts/system.md`。
2. 可选的用户通用规则 `~/.my-agent/AGENTS.md`。
3. 可选的当前工作区根目录 `AGENTS.md`；不会向父目录递归查找。
4. 本次 Run 的附加指令：API 的 `instructions`，或配置字段 `instructions`／环境变量 `MY_AGENT_INSTRUCTIONS`。项目运行时生成的项目指令也从这一入口传入。

后面的文本不会替换基础指令。两份 `AGENTS.md` 分别限 64 KiB，必须是 UTF-8；工作区文件不能通过符号链接越过工作区。文件缺失则跳过，文件无效或超限则明确报错，不启动该 Run。不要把密钥写入这些指令：有效文本会进入模型请求，并随 `run.started` 事件持久化；事件同时记录每层来源、路径、哈希和基础指令版本，便于核对。

新 Run 开始时读取文件并固定快照。同一 Run 暂停后恢复、Retry 都沿用该快照；会话的下一次 Follow-up 是新 Run，会重新读取文件。指令计入输入 Token 预算，不能依赖摘要压缩腾出空间。`AGENTS.md` 只提供任务指导，不能授权工具、扩大工作区或绕过审批；实际权限仍由运行时策略决定。

目前不支持用系统路径中的文件完全替换基础指令，也不扫描父级目录的多层 `AGENTS.md`。

## 本地开发推荐

`~/.my-agent/settings.json`：

```json
{
  "provider": "demo"
}
```

需要把当次命令限制在某个目录时，在该目录启动，或设置 `MY_AGENT_WORKSPACE`。

需要隔离命令时可切换到容器 backend：

```dotenv
MY_AGENT_SANDBOX_BACKEND=container
MY_AGENT_SANDBOX_CONTAINER_IMAGE=python:3.13-alpine
MY_AGENT_SANDBOX_CONTAINER_RUNTIME=docker
```

容器默认断网、只挂载工作区、只读根文件系统，并限制 CPU、内存、进程数和执行时间。工具产物写入
工作区后由宿主读取。要启用具名容器网络，必须在 composition root 中显式加入允许列表。

`workspace/` 与源码目录分离。文件工具和命令工具不能通过 `..` 访问该目录之外的内容；目录中的
运行产物默认被 Git 忽略。

Web 与浏览器只接受 HTTP(S)，目标和每次 redirect 都必须命中 `MY_AGENT_NETWORK_ALLOWED_DOMAINS`，并且
默认拒绝私网地址；两者每次调用均为 R2 审批。浏览器同时用 host resolver 规则阻止页面 redirect 和
子资源访问白名单外域名。MCP server 不能由模型动态指定，只能从 `MY_AGENT_MCP_SERVERS` 选择；默认协议
版本为 `2026-07-28`，旧 server 可显式配置例如 `2025-11-25`。

Web 搜索使用 SearXNG 的 JSON Search API；对应实例必须启用 JSON format。搜索 endpoint、普通网页读取和
下载都继续受相同域名白名单、私网开关、R2 审批、超时和大小限制约束。例如：

```dotenv
MY_AGENT_WEB_SEARCH_ENDPOINT=https://search.example.com/search
MY_AGENT_NETWORK_ALLOWED_DOMAINS=["search.example.com","docs.example.com"]
```

搜索结果中的任意 URL 只是外部不可信数据，不会自动获得访问权；只有目标域名已在白名单且用户批准后，
`web_fetch`、`browser_render` 或 `web_download` 才能实际读取。`web_download` 还要求相对工作区路径，超限
响应不会写入部分文件，成功文件会进入现有内容寻址 Artifact 生命周期。

### 交互式浏览器

配置 Chrome/Chromium/Edge 后始终提供只读 `browser_render`。同时发现 Node.js 22+ 时，本地模式还会注册
`browser_interact`；container 模式不会猜测镜像内容，必须同时显式配置镜像内的浏览器路径和
`MY_AGENT_BROWSER_AUTOMATION_RUNTIME`。一次调用最多执行 20 个明确步骤，可填写、点击、提交、等待和下载
一个文件；整个步骤序列绑定到一次 R2 动作预览和审批。浏览器使用每次调用独立的临时 profile，结束后删除。

初始 URL、跳转和子资源继续受域名白名单约束；下载只能写入不存在的工作区相对路径，成功后进入 Artifact。
凭据用 `secret://name` 传入，只在已允许工具和域名的最终执行边界解析，返回的 URL、标题与 DOM 还会再次
消除秘密回显。付款与 CAPTCHA 操作不在支持范围；当前拒绝明显相关的 URL、选择器和下载目标，但这不是对
任意网站业务语义的完美分类器，用户仍须核对动作预览。

### 文件解析与成品

`inspect_file` 当前支持 UTF-8 文本、Markdown、JSON、CSV 和带文本层的 PDF。它会实际解析内容：损坏的
JSON、列数不一致的 CSV、加密/损坏 PDF 或不支持的扩展名都会失败。单个源文件上限 10 MiB、PDF 上限
100 页，返回模型的正文默认 20,000、最大 40,000 字符。扫描 PDF 和图片不会自动 OCR。

`write_text_file` 可选接收 `source_paths`，用于把生成文件与输入文件的 SHA-256 内容地址写入
`artifact.created.derived_from`。这不是权限参数：所有源和目标仍必须在当前 workspace 内，命令型清洗或
转换仍按 `MY_AGENT_SANDBOX_BACKEND` 进入既有 Sandbox，写入继续受 Policy、审批和幂等约束。

### 代码仓库任务

把 `MY_AGENT_WORKSPACE` 指向待处理仓库后，非项目 Run 可直接使用该仓库；项目 Run 仍使用项目隔离子目录。
`list_workspace_files`、`search_workspace_text` 和 `inspect_git_changes` 只读自动执行；测试、构建、格式化等
通用命令使用 `run_command`，要求 R2 审批。已识别的 Git 写操作、包安装和 shell 命令会被引导到要求 R3
双重确认的 `run_high_risk_command`。这种命令词法分类不是对任意程序副作用的完整保证：例如解释器或脚本仍可
间接产生高影响操作，审批时必须核对完整参数；不可信代码应使用容器隔离。Container 模式下，镜像必须自行包含 Git 与项目需要的
语言/构建依赖；默认 `python:3.13-alpine` 只用于最小 Python 命令隔离，不是通用开发镜像。

文件列表和工作区文本搜索都返回 `next_cursor`，可在结果或文件扫描上限处继续读取；目录内容变化后，
基于遍历位置的游标可能失效，应重新检索。大型工具结果通过 `tool_result_read` 按字节读取，或用
`tool_result_search` 按关键词搜索；搜索每次默认最多扫描 1 MiB，并以 `next_offset_bytes` 继续。
若读取范围切开 UTF-8 字符，结果额外提供 `content_base64` 以保留该范围的精确原始字节。

工具参数和 MCP environment 只携带 `secret://name`。组合根在最终执行边界按 `allowed_tools` 和可选
`allowed_domains` 解析；模型、AgentEvent、普通 Trace 和工具返回都只保留 reference。示例 JSON 中的值
必须由部署环境注入，不能提交真实凭据：

```dotenv
MY_AGENT_NETWORK_ALLOWED_DOMAINS=["api.example.com","*.docs.example.com"]
MY_AGENT_SECRET_DEFINITIONS=[{"name":"service-token","value":"<从部署环境注入>","allowed_tools":["web_fetch"],"allowed_domains":["api.example.com"]}]
```

## PostgreSQL

```dotenv
MY_AGENT_DATABASE_URL=postgresql+asyncpg://agent:password@127.0.0.1:5432/my_agent
```

应用启动时会通过 Alembic 升级到最新数据库 revision。生产环境仍应在发布流程中单独运行和审查迁移，
并使用密钥管理服务提供密码。

## DeepSeek

项目内置 `https://api.deepseek.com` 和 `deepseek-v4-pro`，只需提供密钥：

```dotenv
MY_AGENT_PROVIDER=deepseek
MY_AGENT_DEEPSEEK_API_KEY=你的密钥
```

API Key 不得写入 Python、测试、README 或提交到 Git。写在用户目录的 `settings.json` 或进程环境变量中；生产环境应使用
系统环境变量或密钥管理服务。

## 本地 OpenAI-compatible

本地兼容服务使用 Chat Completions 协议。base URL 和模型必须显式配置；adapter 当前只声明已经验收的
非流式文本和 tool calling，reasoning、prompt cache 与原生流式能力保持关闭。没有密钥的本地服务无需
伪造用户凭据，内部传输占位值不会进入 AgentEvent：

```dotenv
MY_AGENT_PROVIDER=compatible
MY_AGENT_MODEL=local-model-name
MY_AGENT_COMPATIBLE_BASE_URL=http://127.0.0.1:11434/v1
```

如服务要求认证，再通过环境或 `settings.json` 的 `compatible_api_key` 设置密钥。base URL 不得使用
`http://user:password@host/` 形式，避免凭据混入配置快照、错误或日志。

## 安全默认值

R0 无 Secret 的只读工具自动执行。R1 仅限工作区写入，默认自动执行，可通过配置关闭；关闭后用户可
只批准当前动作，或向当前会话授予同名、同版本、同作用域的 R1 权限，并可显式撤销。R2 必须逐次批准，
不能扩展成会话授权。R3 必须对同一 action digest 先批准、再二次确认。仅改变 Prompt 或外部页面内容不能
替代这层确定性检查。

Phase 1 已覆盖 Run/Turn/Model/Context/Policy/Approval/Sandbox/Storage Span、事件派生 Metrics、脱敏审计和
本机 Trace/P50/P95 面板。默认可观测为 **纯本地**：AgentEvent 时间线 + RecentSpan，经 `my-agent serve`
打开 **只读** Web Workbench 查看（不含 Agent 运行；运行请用 TUI/CLI）。详见
[本地可观测方案](../development/observability-local-plan.md)。

可选 Telemetry 环境变量：

```dotenv
MY_AGENT_TELEMETRY_ENVIRONMENT=local
MY_AGENT_TELEMETRY_SAMPLE_RATIO=1.0
MY_AGENT_TELEMETRY_AUDIT_CONSOLE_ENABLED=false
```
