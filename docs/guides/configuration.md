# 配置说明

配置由环境变量或根目录 `.env` 提供，环境变量前缀统一为 `MY_AGENT_`。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MY_AGENT_PROVIDER` | `demo` | `demo`、`openai` 或 `deepseek` |
| `MY_AGENT_MODEL` | 按 Provider 决定 | 可选的模型覆盖值 |
| `MY_AGENT_DEEPSEEK_API_KEY` | 空 | DeepSeek 密钥，仅从环境或 `.env` 读取 |
| `MY_AGENT_DATABASE_URL` | `sqlite+aiosqlite:///./my-agent.db` | SQLAlchemy 异步数据库 URL |
| `MY_AGENT_WORKSPACE` | `./workspace`（项目配置） | 文件和命令工具允许访问的独立根目录 |
| `MY_AGENT_MAX_TURNS` | `12` | 一次 run 最多模型轮数 |
| `MY_AGENT_MODEL_MAX_ATTEMPTS` | `3` | 可恢复 Provider 错误的最大尝试次数 |
| `MY_AGENT_MODEL_TIMEOUT_SECONDS` | `60` | 单次 Provider 调用超时 |
| `MY_AGENT_MODEL_REQUESTS_PER_MINUTE` | `0` | 客户端每分钟限流；`0` 表示关闭 |
| `MY_AGENT_COMPACTION_ENABLED` | `true` | 是否启用自动上下文压缩 |
| `MY_AGENT_COMPACTION_THRESHOLD_TOKENS` | `8000` | 触发压缩的估算 Token 阈值 |
| `MY_AGENT_COMPACTION_KEEP_RECENT_ITEMS` | `4` | 压缩时保留的最近对话项数 |
| `MY_AGENT_AUTO_APPROVE_WORKSPACE_WRITES` | `true` | 是否自动允许 R1 工作区写入 |
| `OPENAI_API_KEY` | 空 | 仅 OpenAI Provider 使用 |

## 本地开发推荐

```dotenv
MY_AGENT_PROVIDER=demo
MY_AGENT_DATABASE_URL=sqlite+aiosqlite:///./my-agent.db
MY_AGENT_WORKSPACE=./workspace
```

`workspace/` 与源码目录分离。文件工具和命令工具不能通过 `..` 访问该目录之外的内容；目录中的
运行产物默认被 Git 忽略。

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
