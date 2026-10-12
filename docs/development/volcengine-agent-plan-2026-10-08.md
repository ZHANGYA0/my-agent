# 火山方舟 Agent Plan Provider 接入与验证（2026-10-08）

## 范围与依据

新增独立的 `volcengine` Provider，面向用户订阅的火山方舟 **Agent Plan**，不替换现有直连 DeepSeek Provider。固定 OpenAI 兼容 Responses 基地址为 `https://ark.cn-beijing.volces.com/api/plan/v3`；默认模型 `deepseek-v4.1-flash`，`MY_AGENT_MODEL` 可切换同一订阅中的其他模型。Agent Plan 订阅密钥与普通方舟按量付费密钥不通用，代码仅从 `MY_AGENT_VOLCENGINE_API_KEY` 或系统用户配置读取，不包含真实密钥。

官方依据：[Agent Plan OpenAI 接入](https://docs.volcengine.com/docs/ark/agent-plan-enterprise-other-tools?lang=zh)、[模型与 Responses API 示例](https://docs.volcengine.com/docs/ark/agent-plan-enterprise-opencode?lang=zh)。已登记 `deepseek-v4.1-flash`、`deepseek-v4-flash`、`deepseek-v4-pro` 和 `ark-code-latest` 的保守 Agent Plan 上下文、单次输出及超时参数；未登记模型不猜测参数，沿用项目通用预算。Provider、模型和密钥均可独立于现有 DeepSeek 接入切换。

## 实现

- `src/my_agent/models/providers/volcengine.py`：固定 Agent Plan 端点、模型参数表与 Responses 适配器；不持有硬编码凭据。
- `src/my_agent/composition/settings.py`：新增 Provider 值和 `SecretStr` 密钥字段，默认模型随 Provider 切换。
- `src/my_agent/composition/bootstrap.py`：单 Provider 和显式模型路由均识别参数表；运行时上下文、输出预留、摘要预算和超时随已登记模型切换。
- CLI、GAIA 运行器、最小 Provider 验证脚本和用户文档同步接受 `volcengine`。
- 真实密钥保存在当前 Windows 用户环境变量 `MY_AGENT_VOLCENGINE_API_KEY`，未写入工程 `.env`、源码、文档或测试。已有终端可能需要重新打开才能读取新用户环境变量。

## 真实兼容性问题与处理

最初沿用 OpenAI SDK 的 Responses **流式**接口。单次非流式调用能回答，也能返回结构化工具调用，但完整 Agent 循环首轮失败；本地运行 `9e0d125c-319e-4e7d-a98d-20d4cdc71d8e` 的事件为 `model.failed → run.failed`，错误是 `TypeError: unsupported operand type(s) for +=: 'NoneType' and 'str'`。复现堆栈指向 OpenAI SDK `openai/lib/streaming/responses/_responses.py` 的 `output.arguments += event.delta`：Agent Plan 流中的首个 function-call item 将 `arguments` 设为 `null`，随后才发参数增量。这是当前端点输出与所用 SDK 流式累积器的兼容问题；不能把它当作模型答题错误。

首次接入采用局部、保守的兼容处理：Volcengine Provider 使用非流式 Responses 请求，随后向 Runtime 合成稳定事件，显式声明 `streaming=False`。这保留了工具闭环，但没有逐字流式显示。后续的官方 SDK 验证与恢复记录见下文。

## 验证结果

1. 单元和集成测试：新 Provider 密钥脱敏、默认模型、切换 `ark-code-latest` 参数、缺密钥报错、工具调用格式、非流式事件合成及 Runtime 预算检查均通过。
2. 真实 API 非流式短回答：`deepseek-v4.1-flash` 返回有效输出，输入/输出/总 token 为 39/14/53；不保存正文。
3. 真实 API 工具调用：`deepseek-v4.1-flash` 返回结构化 `echo` 工具请求，输入/输出/总 token 为 309/53/362。
4. 摘要器所需请求形状：真实 API 接受 `reasoning_effort=minimal` 与 JSON object 输出模式的组合，返回可解析的 `{"ok":true}`；仅记录验证布尔值与 58 个输出 token，不保存正文。
5. 完整 Agent 循环：本地运行 `85122c8d-ffda-4264-9fe5-372bb485f28a` 依次发生 `tool.proposed → tool.authorized → tool.started → tool.completed → run.completed`，终态 `completed`。事件仍在用户级本地会话库中，报告不复制模型正文。
6. 静态检查：Ruff 目标文件通过；Pyright 为 0 errors、0 warnings。`uv run --extra public-eval python -m pytest -q` 全套 **388 passed、9 skipped**。直接运行 `uv run pytest -q` 时在 GAIA 测试收集阶段遇到 `scripts.run_gaia_eval` 搜索路径问题，改用项目模块方式后全套通过；不是本 Provider 的失败。

首次接入没有对 GAIA 题目跑火山模型，因此不声称该模型的 GAIA 正确率；也没有验证其他模型名称的真实 API 调用。以上是首次接入阶段的非流式基线。

## 后续：官方 Ark SDK 恢复流式（2026-10-08）

火山官方 [Ark Runtime Python SDK](https://github.com/volcengine/ark-runtime-python) 提供 `AsyncArk`、自定义 `base_url` 和 `responses.create(stream=True)`。先在隔离环境使用 `arkruntime 0.8.0`、Agent Plan 专属 `/api/plan/v3` 与 `deepseek-v4.1-flash` 测试，未使用普通按量付费 `/api/v3`。探针为 `scripts/probe_volcengine_arkruntime.py`，只打印事件类型、字段类型、token 用量，不记录 API Key、请求正文或模型正文。

隔离现场：文本请求收到 `response.output_text.delta` 和 `response.completed`；工具请求收到 10 个 `response.function_call_arguments.delta` 与 `response.completed`。工具项刚加入时 `arguments` 的类型仍为 `NoneType`，但官方 SDK 没有发生 OpenAI SDK 高级流式累积器的 `None += str` 错误；最终工具参数类型为 `str`。两次响应状态均为 `completed`。

实现仅将火山 Provider 的客户端换成官方 `AsyncArk`，仍复用项目现有的 Responses 请求构造与领域归一化；原有 OpenAI SDK 依赖和其他 Provider 不变。流中仅实时转发文本和推理增量，工具调用与用量从 `response.completed` 提取。`response.incomplete`、`response.failed` 或缺少最终完成事件都会报错，不会将半成品当作成功。官方 Ark Response 没有 `output_text` 便捷属性，因此共享归一化在缺少该属性时从标准 `output[].content[]` 提取文本；OpenAI 原路径保留原有属性优先级。

项目内真实调用结果（只保留元数据）：流式短回答收到 1 个文本增量，输入/输出/总 token 为 39/15/54；流式工具调用返回 1 个 `echo` 工具请求，token 为 309/53/362；非流式工具调用仍通过，token 为 309/51/360。完整 Agent 运行 `b02efb6b-0a76-4e1f-aab8-fc51defbb9ff` 在用户级本地会话库中可核验：状态 `completed`，`tool.proposed → tool.authorized → tool.started → tool.completed`，后续有 5 次 `message.delta`，最终回答 17×19=323。没有把模型正文或凭据复制进本报告。

验收：单元测试覆盖初始 `arguments=null`、官方 SDK 无 `output_text` 属性、缺少完成事件、`response.incomplete` 与 `response.failed`。Ruff 目标文件检查通过，Pyright 为 0 errors、0 warnings；`uv run --extra public-eval --extra dev python -m pytest -q` 全套 **392 passed、9 skipped**。该验证不包含 GAIA 正确率，也不代表所有 Agent Plan 模型均已实测。
