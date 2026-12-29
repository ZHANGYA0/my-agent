# My Agent

一个以“完全透明、完全可控、长期可演进”为目标的 Python Agent Runtime。

这里的“全自研”不是重新训练大模型，而是：除 LLM 本身和通用基础库外，Agent 循环、状态机、
上下文、工具协议、权限、暂停恢复、事件存储、沙箱接口与评测体系都由本项目掌握。OpenAI
Agents SDK 只作为对照组，不进入主 Runtime。

> 当前版本已完成 Phase 0A、Phase 0B、Phase 1 和 Phase 2。Phase 2 已形成项目/附件、网页来源、
> 文件与数据成品、代码任务和受审批浏览器操作闭环，冻结的四类真实 DeepSeek 任务连续两轮 8/8
> 通过。OpenAI/Anthropic 云端凭据缺失仍是明确接受的外部条件风险，不能把 contract 测试表述为
> 真实 Provider 证据。

## 全题集评测结果汇总

**历史最佳成绩（截至 2026-11-09）**

| 评测范围 | 历史通过题数 | 通过覆盖率 |
| --- | ---: | ---: |
| **GAIA validation 全题集** | **148 / 165** | **89.70%** |
| GAIA Level 1 | 53 / 53 | 100.00% |
| GAIA Level 2 | 76 / 86 | 88.37% |
| GAIA Level 3 | 19 / 26 | 73.08% |
| **Terminal-Bench 2.1 全题集** | **83 / 89** | **93.26%** |

统计方式、来源与原始单批成绩见[全题集评测结果汇总](docs/development/benchmark-results-2026-11-09.md)。均非官方榜单成绩。

### 长任务对比 · 2026-12-23

[火山引擎 64K 窗口复测](docs/research/long50-2026-12-20/semantic-recovery-full/README.md)使用 50 道增加了历史编号核验的 LongBench v2 改编题。My-Agent 从 **32/50 提升到 33/50**，新增通过 3 题，退化 2 题。总 Token 下降 16.7%，平均耗时下降 26.7%，整体压缩从 29 次降至 10 次。两道题贡献了约 89% 的 Token 净节省，单题 Token 中位数上升 6.7%。

[两道退化题各跑五次](docs/research/long50-2026-12-20/semantic-recovery-full/recheck.md) · [早期 DeepSeek 直连四套 Agent 对照](docs/research/long50-2026-12-20/full-digest/README.md)

## 现在能做什么

- 运行自研多轮 Agent loop；模型可在多轮中反复请求工具。
- 将每一步记录为不可变事件，并从事件重建运行状态。
- 工具按 R0–R3 风险分级；高风险工具自动暂停，批准或拒绝后继续。
- 离线 `demo` Provider，无 API Key 也能验证完整工具闭环。
- OpenAI、DeepSeek Responses API 与 Anthropic Messages API Provider，厂商对象只存在于 adapter 内。
- SQLite 本地持久化；同一适配器已通过 PostgreSQL 真实进程与跨进程恢复验证。
- CLI、普通 HTTP API 和 NDJSON 流式事件 API。
- 工作区文件工具（含文本/Markdown/JSON/CSV/PDF 真实解析和产物 lineage），以及可切换的受限本地进程、
  Docker 容器和 Windows WSL Bubblewrap Sandbox adapter；图片文字可选本地 OCR。
- 有界仓库文件浏览、文本搜索、Sandbox 内测试/构建和只读 Git diff；commit/push 等写操作保持明确审批。
- Web 搜索、普通/JavaScript 页面读取、来源引用，以及经逐次审批的表单填写、点击、提交和下载。
- OpenAI Agents SDK 独立对照 runner，可输出归一化 JSON 评测记录。
- [上下文压缩原理与故障排查](docs/development/context-compression.md)涵盖预算预测、历史保护、摘要降级和工具结果回查。
- Provider 超时、客户端限流、错误分类和指数退避重试。
- 工具参数 JSON Schema 运行时校验，以及副作用工具幂等键和恢复防重。
- Alembic 数据库迁移和 PostgreSQL 同 run 事务锁。
- 持久 Conversation/Session：向已有会话追加消息时创建独立 Run，并从原始事件恢复有限对话历史。
- 本地 Skill：发现用户级和工作区 `SKILL.md`，按需读取正文与参考文件，保留运行快照；
  使用方式见 [Skill 指南](docs/guides/skills.md)。

## 三分钟运行

项目要求 Python 3.12+，推荐 3.13，并使用 [uv](https://docs.astral.sh/uv/) 管理环境。

```powershell
uv sync --extra dev
uv run my-agent run "/echo 你好，Agent"
```

预期输出包含：

```text
status: completed
工具返回: 你好，Agent
```

这里实际发生了两次模型循环：第一次 `demo` Provider 请求 `echo` 工具，Runtime 执行并回填结果；
第二次 Provider 根据工具结果给出最终答复。

### 本地观测

在一个终端运行 `uv run my-agent observe`，等待 [Phoenix](http://127.0.0.1:6006)
启动后，在另一个终端正常使用 `uv run my-agent`。打开 Phoenix 的 `my-agent` 项目，
按 Session 查看会话，按 Trace 查看运行、模型和工具耗时。只需启动一个 Phoenix 实例。
首次启动由 uvx 单独安装服务端。未启动时 Agent 照常运行，错过的 Trace 不会自动补传。

默认仅向本机导出脱敏元数据。开启模型和工具正文采集、补录历史记录与关闭方法见
[Phoenix 使用指南](docs/guides/phoenix.md)。

### 启动 API

```powershell
uv run my-agent serve
```

打开 `http://127.0.0.1:8000/docs` 查看交互式接口文档，或调用：

```powershell
curl.exe -X POST http://127.0.0.1:8000/v1/runs `
  -H "Content-Type: application/json" `
  -d '{"input":"/echo hello"}'
```

响应中的 `conversation_id` 可用于继续对话：

```powershell
uv run my-agent follow-up <conversation-id> "继续说明刚才的结果"
```

也可调用 `POST /v1/conversations/{conversation_id}/messages`，并通过
`GET /v1/conversations/{conversation_id}` 从事件重建完整会话投影。

Agent 的基础指令随代码版本打包在 `src/my_agent/prompts/system.md`。可选的用户通用规则写在
`~/.my-agent/AGENTS.md`，当前工作区的规则写在工作区根目录 `AGENTS.md`；当次指令可通过
`MY_AGENT_INSTRUCTIONS` 或 API 的 `instructions` 提供。新 Run 按这个顺序装配并记录快照；
继续对话会重读文件，正在执行的 Run 和 Retry 使用原快照。详见[配置说明](docs/guides/configuration.md#agent-指令)。

`web_search` 推荐使用 Exa：在用户级 `~/.my-agent/settings.json` 中设置 `exa_api_key`，并将
`api.exa.ai` 加入 `network_allowed_domains`。已有 SearXNG 与 DDGS/Bing 配置继续兼容；
具体设置和审批边界见[配置说明](docs/guides/configuration.md)。

## 使用 OpenAI 模型

在 `~/.my-agent/settings.json` 中写入：

```json
{
  "provider": "openai",
  "model": "gpt-5-mini",
  "openai_api_key": "你的密钥"
}
```

也可以只在当前进程设置 `OPENAI_API_KEY`、`MY_AGENT_PROVIDER` 和 `MY_AGENT_MODEL`。环境变量覆盖 JSON。

运行：

```powershell
uv run my-agent run "读取 README.md，总结项目目标"
```

OpenAI adapter 调用 Responses API，但使用 `store=False`；项目自己的本地事件仍是事实源。核心层
不会导入 OpenAI SDK 类型。

## 使用 DeepSeek 模型

DeepSeek 的 API 地址和默认模型已经内置：

```text
Base URL: https://api.deepseek.com
Model: deepseek-flash (DeepSeek-V4.1-Flash)
```

配置中也接受便于辨认版本的 `deepseek-v4.1-flash`；Provider 会在请求边界将它映射为
DeepSeek 官方 API 模型名 `deepseek-flash`。

密钥不进入源码。临时运行：

```powershell
$env:MY_AGENT_PROVIDER = "deepseek"
$env:MY_AGENT_DEEPSEEK_API_KEY = "你的密钥"
uv run my-agent run "必须调用 echo 工具，把 hello 原样返回"
```

联调时可显示完整事件序列：

```powershell
uv run my-agent run "调用 echo 工具" --show-events
```

长期本地使用写入 `~/.my-agent/settings.json`，所有工作区共用：

```json
{
  "provider": "deepseek",
  "deepseek_api_key": "你的密钥"
}
```

如需覆盖内置模型，再设置 `MY_AGENT_MODEL`。

火山方舟 Agent Plan 也可作为独立 Provider 使用：设置 `MY_AGENT_PROVIDER=volcengine` 和系统环境变量 `MY_AGENT_VOLCENGINE_API_KEY`，默认选用 `deepseek-v4.1-flash`；通过 `MY_AGENT_MODEL` 可切换同一订阅支持的模型。它使用 Agent Plan 专属地址和密钥，不能与普通方舟按量付费 API 混用。详见[配置说明](docs/guides/configuration.md#火山方舟-agent-plan)。

Agent 的文件读写和命令执行默认限制在根目录的 `workspace/` 中。该目录的运行产物被 Git 忽略，
只保留 `.gitkeep` 以确保目录结构存在。

## 一次运行如何流转

```text
用户输入
  ↓
组装上下文 → 调用模型
  ↓
模型给最终答案？ ── 是 ─→ 保存答案 → 完成
  │
  否，模型请求工具
  ↓
工具风险策略
  ├─ 允许 → 执行 → 结果回填 → 再次调用模型
  ├─ 要批准 → 暂停 → 用户决定 → 恢复
  └─ 拒绝 → 错误结果回填 → 再次调用模型
```

循环次数不是固定的一次或两次。只要模型仍在请求工具，且没有达到 `max_turns`、失败或暂停，
Runtime 就会继续。

## 项目结构

```text
src/my_agent/
├─ domain/       # 纯领域模型：事件、对话项、运行状态
├─ runtime/      # 自研循环、状态重放、暂停恢复
├─ context/      # 上下文组装与显式压缩
├─ models/       # 模型协议和厂商 adapters
├─ tools/        # 工具协议、注册表、执行器、内置工具
├─ policy/       # 风险分级和批准策略
├─ sandbox/      # 命令执行隔离协议与本地 adapter
├─ storage/      # 事件存储协议与数据库 adapters
├─ memory/       # 长期记忆协议（实现属于后续阶段）
├─ application/  # 用例服务
├─ composition/  # 唯一装配入口
└─ apps/         # CLI 和 FastAPI
```

依赖方向由架构测试守护：OpenAI、FastAPI、SQLAlchemy 等框架不能渗入核心模块。

## 文档导航

- [文档总览](docs/README.md)
- [技术调研与选型](docs/research/agent-technology-selection.md)
- [架构总览](docs/architecture/overview.md)
- [`run()` 调用时序图](docs/architecture/run-sequence.md)
- [模块职责与依赖规则](docs/architecture/modules.md)
- [Agent 状态管理](docs/architecture/state-management.md)
- [事件、状态与暂停恢复](docs/architecture/events-and-state.md)
- [代码阅读指南](docs/development/code-reading-guide.md)
- [配置说明](docs/guides/configuration.md)
- [增加模型 Provider](docs/guides/add-model-provider.md)
- [增加工具](docs/guides/add-tool.md)
- [沙箱与权限](docs/guides/sandbox-and-permissions.md)
- [测试策略](docs/development/testing.md)
- [调试指南](docs/development/debugging.md)
- [项目路线图](docs/development/roadmap.md)
- [Phase 1 实施记录](docs/development/phase-1-daily-agent.md)
- [Phase 2 实施记录](docs/development/phase-2-general-agent.md)
- [Phase 2 功能说明](docs/development/phase-2-general-agent-readable.md)
- [Phase 2 退出报告](docs/development/phase-2-exit-report.md)
- [指令装配实施记录](docs/development/instruction-assembly-implementation-log.md)
- [工具层加固记录](docs/development/tool-layer-hardening-log.md)
- [公开 Agent 基准接入与验证边界](docs/development/public-agent-benchmark-integration.md)

## 验证

```powershell
uv run ruff check .
uv run pyright
uv run pytest
```

## 当前最重要的边界

- `LocalProcessSandbox` 不是强安全边界；不可信代码应切换 `DockerContainerSandbox`，或在 Windows
  本机评测中选择经过隔离预检的 `WslBubblewrapSandbox`。后者不具备 Docker 的 cgroup 与镜像治理；
  交互式浏览器在 container 模式还要求镜像内显式提供 Node.js 22+ 与 Chrome。
- 上下文压缩是估算触发器，不是 Provider 精确计费 tokenizer；真实模型升级时仍应运行压缩回归集。
- PostgreSQL 已串行化同一 run 的事件追加；跨 worker 的 run lease、取消和心跳属于 Phase 3。
- 跨项目长期记忆、个人连接器和主动调度是有真实需求门槛的条件候选，不默认写入“推断出的用户偏好”。

这些限制是明确的工程边界，不会用模糊的“SDK 已支持”来代替实现细节。
