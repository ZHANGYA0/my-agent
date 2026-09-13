# 配置说明

配置由环境变量或根目录 `.env` 提供，环境变量前缀统一为 `MY_AGENT_`。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MY_AGENT_PROVIDER` | `demo` | `demo`、`openai`、`deepseek` 或 `anthropic` |
| `MY_AGENT_MODEL` | 按 Provider 决定 | 可选的模型覆盖值 |
| `MY_AGENT_DEEPSEEK_API_KEY` | 空 | DeepSeek 密钥，仅从环境或 `.env` 读取 |
| `MY_AGENT_ANTHROPIC_API_KEY` | 空 | Anthropic 密钥，仅从环境或 `.env` 读取 |
| `MY_AGENT_DATABASE_URL` | `sqlite+aiosqlite:///./my-agent.db` | SQLAlchemy 异步数据库 URL |
| `MY_AGENT_WORKSPACE` | `./workspace`（项目配置） | 文件和命令工具允许访问的独立根目录 |
| `MY_AGENT_SANDBOX_BACKEND` | `local` | `local` 或 `container`；后者要求 Docker-compatible CLI |
| `MY_AGENT_SANDBOX_CONTAINER_IMAGE` | `python:3.13-alpine` | container backend 使用的固定镜像 |
| `MY_AGENT_SANDBOX_CONTAINER_RUNTIME` | `docker` | Docker-compatible CLI 名称或绝对路径 |
| `MY_AGENT_ALLOW_PRIVATE_NETWORK_TOOLS` | `false` | 是否允许 Web/浏览器访问回环或私网；启用代表部署方显式接受风险 |
| `MY_AGENT_BROWSER_EXECUTABLE` | 自动发现 | Chrome/Chromium/Edge 可执行文件；container 模式需显式配置镜像内路径 |
| `MY_AGENT_MCP_SERVERS` | `[]` | JSON 数组；预先配置 MCP server 名、executable、arguments、cwd、timeout 和协议版本 |
| `MY_AGENT_MAX_TURNS` | `12` | 一次 run 最多模型轮数 |
| `MY_AGENT_MODEL_MAX_ATTEMPTS` | `3` | 可恢复 Provider 错误的最大尝试次数 |
| `MY_AGENT_MODEL_TIMEOUT_SECONDS` | `60` | 单次 Provider 调用超时 |
| `MY_AGENT_MODEL_REQUESTS_PER_MINUTE` | `0` | 客户端每分钟限流；`0` 表示关闭 |
| `MY_AGENT_COMPACTION_ENABLED` | `true` | 是否启用自动上下文压缩 |
| `MY_AGENT_COMPACTION_THRESHOLD_TOKENS` | `8000` | 触发压缩的估算 Token 阈值 |
| `MY_AGENT_COMPACTION_KEEP_RECENT_ITEMS` | `4` | 压缩时保留的最近对话项数 |
| `MY_AGENT_CONVERSATION_HISTORY_MAX_MESSAGES` | `20` | Follow-up 携带的最近先前用户/助手消息上限；`0` 表示不携带 |
| `MY_AGENT_TELEMETRY_ENABLED` | `false` | 启用最小 OpenTelemetry Span；默认不采集 Prompt、工具正文或 Secret |
| `MY_AGENT_AUTO_APPROVE_WORKSPACE_WRITES` | `true` | 是否自动允许 R1 工作区写入 |
| `OPENAI_API_KEY` | 空 | 仅 OpenAI Provider 使用 |

## 本地开发推荐

```dotenv
MY_AGENT_PROVIDER=demo
MY_AGENT_DATABASE_URL=sqlite+aiosqlite:///./my-agent.db
MY_AGENT_WORKSPACE=./workspace
```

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

Web 与浏览器只接受 HTTP(S)，默认拒绝私网目标且每次调用均为 R2 审批。MCP server 不能由模型动态
指定，只能从 `MY_AGENT_MCP_SERVERS` 选择；默认协议版本为 `2026-07-28`，旧 server 可显式配置例如
`2025-11-25`。环境变量中的 JSON 配置不得包含明文 secret；凭据引用在 1.7 建设。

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

API Key 不得写入 Python、测试、README 或提交到 Git。`.env` 已在 `.gitignore` 中；生产环境应使用
系统环境变量或密钥管理服务。

## 安全默认值

R0 只读工具自动执行。R1 仅限工作区写入，默认自动执行，可通过配置关闭。R2 外部副作用或命令、
R3 破坏性操作必须明确批准。仅改变 Prompt 不能替代这层确定性检查。

Phase 0B 只提供 `agent.run`、`agent.model.generate` 和 `agent.tool.execute` 三类 Span。启用
`MY_AGENT_TELEMETRY_ENABLED` 后使用应用宿主已经配置的 OpenTelemetry Tracer；OTLP、Collector、
Langfuse、完整 Metrics 和 Dashboard 在 Phase 1 后续里程碑建设，不属于当前配置范围。
