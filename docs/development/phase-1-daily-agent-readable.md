# Phase 1 单 Agent 功能说明

最近更新：2026-09-19

这是一份面向使用者和维护者的阅读版说明。它不替代
[项目路线图](roadmap.md)，也不替代保留完整过程证据的
[Phase 1 实施记录](phase-1-daily-agent.md)。

本文不按开发时间拆章节，而是把每项能力写成一个独立、可闭环阅读的功能单元。每个单元都按以下顺序说明：

1. 这个功能解决什么问题；
2. 怎样确认它真的可用；
3. 它为什么能安全、稳定地工作；
4. 代码主要实现在哪里。

本文的“如何验证”描述的是从 CLI、API 或 Web 工作台可观察到的功能行为，不以运行某个测试文件或验证脚本
作为功能成立的依据。自动化测试、验证脚本和历史运行记录只用于保存可重复的工程证据，详见
[Phase 1 实施记录](phase-1-daily-agent.md)。

当前结论为 **Phase 1 已完成（风险接受）**。唯一保留风险是缺少 OpenAI 和 Anthropic 的真实云端凭据；
两者已完成协议模拟，但不能算真实云端验证。完整退出结论见
[Phase 1 退出报告](phase-1-exit-report.md)。

## 验证前准备

以下命令均在项目根目录执行。第一次使用时复制环境配置：

```powershell
Copy-Item .env.example .env
```

要验证真实对话能力，至少在 `.env` 中配置一个真实 Provider。以 DeepSeek 为例：

```dotenv
MY_AGENT_PROVIDER=deepseek
MY_AGENT_DEEPSEEK_API_KEY=替换为真实密钥
MY_AGENT_DATABASE_URL=sqlite+aiosqlite:///./my-agent.db
MY_AGENT_WORKSPACE=./workspace
```

先确认命令和 Provider 可用：

```powershell
my-agent --help
my-agent capabilities
```

如果系统找不到 `my-agent`，将下文命令中的 `my-agent` 换成 `uv run my-agent`。命令输出中的
`conversation_id`、`run_id`、`artifact_id` 需要复制到后续命令；文中的 `<conversation_id>` 等占位符不能
原样输入。需要 API、SSE、WebSocket 或 Web 工作台时，另开一个终端启动：

```powershell
my-agent serve
```

服务地址为 `http://127.0.0.1:8000`。本文先给出最短的用户功能路径；需要故障注入或专用 Provider 才能
复现的边界，会明确标为“工程验证”。

---

## 连续对话：可以追问，也可以跨进程继续

### 功能

用户发出第一条消息后，系统会创建一个 Conversation 和一个 Run。后续追问不会重新打开已经结束的 Run，
而是在同一 Conversation 下创建新 Run。这样既能保留完整对话，又不会破坏历史状态。

这个功能支持：

- 在同一会话里连续追问；
- 进程关闭并重新启动后继续会话；
- 每次追问选择新模型；
- 限制带入模型的历史消息数量；
- 拒绝两个请求同时从同一个历史节点分叉。

### 如何验证

1. 发起首轮对话，并从输出中复制 `conversation_id` 和 `run_id`：

   ```powershell
   my-agent run "请记住：项目代号是星河。只回复已记住。" --show-events
   ```

2. 将复制的会话 ID 填入下一条命令：

   ```powershell
   my-agent follow-up <conversation_id> "项目代号是什么？"
   ```

3. 再指定一个已配置的模型创建新 Run：

   ```powershell
   my-agent follow-up <conversation_id> "重复项目代号，并说明这是第几轮。" --model <model_name>
   ```

4. 每条 CLI 命令本身都会创建并关闭一个新进程，因此上述 Follow-up 已验证跨进程读取。如果使用常驻服务，
   则按 `Ctrl+C` 停止 `my-agent serve`，重新启动后再次执行 Follow-up。

5. 查看完整时间线和会话视图：

   ```powershell
   my-agent timeline <conversation_id>
   curl.exe http://127.0.0.1:8000/v1/conversations/<conversation_id>
   ```

6. 并发分叉属于工程验证：让两个客户端在前一 Run 结束后同时向
   `POST /v1/conversations/<conversation_id>/messages` 提交 Follow-up，其中一个应得到 `409`，不能依靠
   人工先后执行两条 CLI 命令验证并发。

功能可用时，应看到：

- 首轮和追问使用不同的 `run_id`；
- 两轮共享同一个 `conversation_id`；
- 第二轮的 `parent_run_id` 指向第一轮；
- 关闭并重建 Runtime 后仍能准确回答依赖上文的问题；
- 旧工具结果、旧审批状态和旧摘要不会被当作新一轮权限继续使用。

### 原理

Conversation 不是一张可随意修改的状态表，而是由同一会话下的 AgentEvent 重建出来的视图。每个 Run
结束后保持不可变，Follow-up 只追加新的事实。

构造模型上下文时，系统只选择此前已完成的用户消息和助手消息，再加入当前 Run 的内容。旧工具调用、
审批状态和压缩过程不会跨 Run 自动继承，因此“记住对话”不会变成“继承权限”或“重复执行副作用”。

### 代码实现细节

- `src/my_agent/runtime/loop.py`：创建首轮 Run 和 Follow-up Run，执行会话链约束。
- `src/my_agent/domain/models.py`：定义 `ConversationProjection`、Run 状态和父子关系。
- `src/my_agent/context/builder.py`：选择可以进入下一轮模型请求的历史内容。
- `src/my_agent/application/service.py`：向 API、CLI 提供统一的会话服务。
- `src/my_agent/apps/api.py`：提供 Conversation 查询和 Follow-up HTTP/SSE 接口。
- `src/my_agent/apps/cli.py`：提供 `run` 和 `follow-up` 命令。
- `src/my_agent/storage/migrations/versions/0002_add_conversation_links.py`：增加会话和父 Run 查询字段。

---

## 实时交互：边生成边显示，并支持取消和纠偏

### 功能

模型生成内容时，用户不必等待整段回答结束，可以实时看到文本增量。运行过程中还可以：

- `cancel`：取消仍在生成或等待审批的任务；
- `steer`：提交纠偏要求，在下一个安全点生效；
- `retry`：用相同输入和配置创建一个新的重试 Run；
- `undo`：让最近一次无工具 Run 不再影响后续上下文，但不删除历史；
- 通过 SSE 或 WebSocket 接收事件；
- 在 WebSocket 输出过程中继续发送纠偏或取消命令。

### 如何验证

1. 保持 `my-agent serve` 运行，在第二个终端发起 SSE 请求。`-N` 用于禁止 curl 缓冲：

   ```powershell
   curl.exe --% -N -X POST http://127.0.0.1:8000/v1/runs/sse -H "Content-Type: application/json" --data-raw "{\"input\":\"请用十个步骤详细解释如何设计一个 Agent Runtime。\"}"
   ```

   这条命令必须保持为一行。`--%` 是 PowerShell 的停止解析符，避免 Windows 将 JSON 双引号删除，或把
   Prompt 中的空格拆成新的 curl 参数。不要等请求结束才判断流式能力：应在连接仍未关闭时持续看到
   `message.delta` 事件。

2. 从最先返回的 `run.started` 事件复制 `run_id`。在 SSE 仍生成时，另开终端提交纠偏：

   ```powershell
   curl.exe --% -X POST http://127.0.0.1:8000/v1/runs/<run_id>/steer -H "Content-Type: application/json" --data-raw "{\"input\":\"后续只保留三点，并改用中文。\"}"
   ```

3. 重新发起一个耗时任务，在它仍生成时取消：

   ```powershell
   curl.exe -X POST http://127.0.0.1:8000/v1/runs/<run_id>/cancel
   ```

4. 对一个已结束且符合条件的 Run 执行 Retry，再对最新的无工具 Run 执行 Undo：

   ```powershell
   my-agent retry <run_id>
   my-agent undo <conversation_id>
   my-agent follow-up <conversation_id> "刚才被撤销的回答还应影响本轮吗？"
   ```

5. 双向控制使用 Web 工作台连接 `/v1/ws`：生成过程中点击 Steering 或 Cancel，然后刷新页面。刷新后仍应从
   服务端时间线看到相同 Run；仅关闭 WebSocket 页面不应生成 `run.cancelled`。

功能可用时，应看到：

- `message.delta` 能按事件顺序拼成最终回答；
- 取消后只出现一个终态，且不再产生文本或工具事件；
- Steering 只应用一次，并且发生在当前模型调用或已开始工具完成之后；
- Retry 使用新的 Run 和模型调用 ID，旧回答不进入重试上下文；
- Undo 后原事件仍存在，只是不再进入未来上下文；
- WebSocket 断开不会被误记成用户主动取消。

### 原理

文本增量、取消请求和纠偏请求都会先写成 AgentEvent。Runtime 只在可恢复的安全点改变执行方向：

- 模型轮先正常闭合，再应用 Steering；
- 已经开始的工具必须先记录成功或失败，不能把已发生的副作用悬空；
- 取消不会删除已生成内容，只会追加取消终态；
- Retry 和 Undo 都通过新 Run 表达，不修改旧 Run；
- WebSocket 只是事件传输通道，不保存另一份运行状态。

因此，即使进程在中途退出，也能从事件序列判断已经发生了什么、哪些请求尚未应用，以及应该从哪里恢复。

### 代码实现细节

- `src/my_agent/runtime/loop.py`：实现 `cancel`、`steer`、`retry`、`undo` 和安全点推进。
- `src/my_agent/runtime/reducer.py`：从增量事件重建输出、待处理纠偏和终态。
- `src/my_agent/runtime/invariants.py`：阻止终态后写入、重复应用纠偏和悬空工具调用。
- `src/my_agent/models/protocol.py`：定义与 Provider 无关的流式事件。
- `src/my_agent/apps/api.py`：实现 Run SSE、Follow-up SSE、控制接口和 `/v1/ws`。
- `src/my_agent/apps/cli.py`：实现 `steer`、`retry`、`undo`、`recover` 和 `resume` 命令。

---

## 模型治理：能力可见、预算可控、失败可降级

### 功能

每个 Run 都可以记录模型实际支持的能力，并限制运行资源。当前可控制：

- 最大轮数、总 Token 和单次最大输出 Token；
- 最长运行时间和估算费用；
- Reasoning 强度；
- 连续重复工具调用次数；
- 任务难度和 Prompt Cache 要求。

配置多个模型路线后，`model=auto` 可以按能力、健康、任务难度和估算成本选择模型。首选模型在输出正文
前发生可重试错误时，可以切换到备选模型；一旦已经输出文本，就不再切换，避免重复回答。

### 如何验证

1. 先查看当前 Provider 明确声明的能力：

   ```powershell
   my-agent capabilities
   ```

2. 分别使用很小的 Token 和时间预算发起任务：

   ```powershell
   my-agent run "写一篇不少于一千字的说明。" --max-total-tokens 20 --show-events
   my-agent run "写一篇不少于一千字的说明。" --max-wall-time-seconds 0.01 --show-events
   ```

3. 如果 `capabilities` 显示 `reasoning: false` 或 `prompt_caching: false`，请求该能力：

   ```powershell
   my-agent run "解决 1+1。" --reasoning-effort high --show-events
   my-agent run "解决 1+1。" --require-prompt-caching --show-events
   ```

   两者都应在真正调用 Provider 前明确失败，而不是忽略要求继续执行。

4. 复制第 2 步产生的 `run_id`，修改 `.env` 中的默认预算后执行：

   ```powershell
   my-agent retry <run_id>
   my-agent timeline <conversation_id>
   ```

   Retry 必须保留原 Run 的预算快照。

5. 自动路由和 Fallback 属于工程验证：需要在 `MY_AGENT_MODEL_ROUTES` 中配置至少两个真实候选，并让首选
   Provider 分别在“首个 delta 前”和“首个 delta 后”失败。普通用户请求不能稳定制造指定时机的上游故障，
   因此不能用一次正常聊天冒充这项验证。

功能可用时，应看到：

- 超过预算前不再调用 Provider；
- Provider 返回超额内容时，Run 不会被标记为成功；
- 不支持 Reasoning 的 Provider 在调用前被拒绝；
- 第三次连续提出相同工具调用时，工具不会再次开始；
- 路由选择和 Fallback 都有事件记录；
- 已输出首个 delta 后不会切换 Provider；
- Retry 继承原 Run 的预算，不会因为进程配置变化而放宽限制。

### 原理

能力不是根据模型名称猜测，而是由 Adapter 明确声明，并在 Run 创建时保存快照。预算同样在
`run.started` 中固化，恢复时使用原始快照。

Runtime 在模型调用前做保守预检，在调用后按 Provider 返回的实际 usage 再检查一次。费用由显式、
带版本的费率计算，不把测试费率当成真实账单。

路由器先过滤不满足能力、健康和预算要求的候选，再按估算成本和稳定优先级选择。每次选择和切换都会
写事件；进程内熔断状态只用于临时优化，不能替代历史事实。

### 代码实现细节

- `src/my_agent/domain/models.py`：定义 `RunBudget`、`ModelPricing` 和能力快照。
- `src/my_agent/models/protocol.py`：定义 Provider 能力和统一模型请求。
- `src/my_agent/models/gateway.py`：处理单 Provider 重试、超时和流式边界。
- `src/my_agent/models/routing.py`：实现候选过滤、成本排序、熔断和 Fallback。
- `src/my_agent/models/providers/`：实现 OpenAI、DeepSeek、Anthropic、Compatible 和 Demo Adapter。
- `src/my_agent/runtime/loop.py`：执行预算预检、后验检查和无进展停止。
- `src/my_agent/composition/settings.py`：接收默认预算、费率和模型目录配置。

---

## 长会话：历史有界，但仍可追溯

### 功能

长会话不会把全部历史无限塞进模型。系统采用“一级摘要段 + 近期原文”的方式控制上下文大小：

- 旧消息按段压缩，最近消息保留原文；
- 摘要数量和原文数量都有上限；
- 超出窗口的内容仍保留在事件库中；
- Undo 后，引用被撤销消息的摘要自动失效；
- Runtime 恢复后可以增量追赶新事件。

### 如何验证

1. 为了不用输入数十轮消息，可在当前 PowerShell 会话临时降低压缩阈值：

   ```powershell
   $env:MY_AGENT_COMPACTION_THRESHOLD_TOKENS="300"
   $env:MY_AGENT_COMPACTION_KEEP_RECENT_ITEMS="2"
   $env:MY_AGENT_CONVERSATION_HISTORY_MAX_MESSAGES="4"
   ```

2. 发起首轮并记录会话 ID：

   ```powershell
   my-agent run "请记住早期事实：登记代码是 ORBIT-7319。"
   ```

3. 使用同一个 `<conversation_id>` 连续追加至少六轮有实质内容的消息：

   ```powershell
   1..6 | ForEach-Object {
     my-agent follow-up <conversation_id> "这是第 $_ 轮，请分别解释 Agent 事件溯源的一个注意点。"
   }
   ```

4. 追问早期事实并查看压缩事件：

   ```powershell
   my-agent follow-up <conversation_id> "最早登记的代码是什么？"
   my-agent timeline <conversation_id>
   ```

   时间线中应出现 `context.conversation_compacted` 和 `context.window_selected`，回答应仍包含
   `ORBIT-7319`。

5. 对最新无工具 Run 执行 `my-agent undo <conversation_id>` 后再次追问。压缩器失败降级需要注入一个失败
   Compactor，属于工程验证，不能通过普通提示词可靠触发。

功能可用时，应看到：

- 摘要输入只包含原始消息，不包含旧摘要；
- 摘要始终是一级摘要，不能冒充系统指令；
- 每条原始消息只进入一个有效摘要段；
- 摘要来源 ID 和 SHA-256 可以重新计算；
- 增量投影与完整事件重放得到相同结果；
- 压缩失败时仍使用有界的原始上下文。

### 原理

摘要只被视为“结构校验通过但事实未验证”的外部数据。即使压缩器返回 system 角色，Runtime 也会把它
降为 user 数据，所以摘要不能覆盖系统指令、审批、Policy 或 Sandbox。

每个摘要保存来源消息、来源范围和指纹。系统只压缩尚未被摘要消费的原始消息，从源头避免递归摘要造成
的信息失真。活跃窗口可以淘汰旧摘要，但不会删除原始事件或摘要事件。

这保证的是“会话可以持续”，不是“模型可以无损记住无限历史”。需要长期稳定召回的事实属于后续记忆治理。

### 代码实现细节

- `src/my_agent/context/builder.py`：组合摘要段和近期原文，执行窗口裁剪。
- `src/my_agent/context/compactor.py`：生成和校验一级摘要。
- `src/my_agent/context/protocol.py`：定义上下文项、来源和信任等级。
- `src/my_agent/context/tokens.py`：估算上下文 Token。
- `src/my_agent/storage/protocol.py`：定义 `load_after`、`load_latest` 等增量读取能力。
- `src/my_agent/runtime/reducer.py`：让增量应用和全量重放保持一致。

---

## 工具执行：有契约、有进度，也能处理大型结果

### 功能

每个工具都必须声明名称、版本、输入输出 Schema、风险等级、副作用、资源范围、幂等方式、超时、重试、
并发上限和最大内联结果大小。

工具执行期间可以报告结构化进度。结果太大时，系统不会静默截断，而是保存完整内容，只把预览、大小、
哈希和有界读取方式返回给模型。

Phase 1 已接入文件、Shell、Web、浏览器和 MCP 五类工具。只有全部为无副作用的 R0 调用时，同一模型响应
中的多个工具才允许并行；只要包含风险调用，就按原顺序串行执行。

### 如何验证

1. 先用离线 Demo Provider 验证完整工具循环：

   ```powershell
   my-agent run "/echo hello" --provider demo --show-events
   ```

   应依次看到 `tool.proposed`、`tool.started`、`tool.completed`，最终输出包含 `hello`。

2. 使用真实 Provider 请求读取文件：

   ```powershell
   my-agent run "必须调用 read_text_file 读取 pyproject.toml，并告诉我项目名。" --show-events
   ```

3. 请求执行 R2 命令。运行应暂停并显示动作预览与批准命令：

   ```powershell
   my-agent run "必须调用 run_command，执行 python --version。" --show-events
   my-agent resume <run_id> --decision approve
   ```

4. 请求写入一个大于内联阈值的文件，然后列出 Artifact：

   ```powershell
   my-agent run "调用 write_text_file，在 workspace 中创建 output.txt，写入一段可识别内容。" --show-events
   my-agent artifacts <conversation_id>
   ```

5. 在工具运行时执行 `my-agent timeline <conversation_id>`，检查 `tool.progress` 是否只位于
   `tool.started` 与唯一终态之间。大型结果分段读取、并发上限、超时和崩溃恢复需要能稳定制造对应结果的
   工具或外部服务，属于工程验证。

功能可用时，应看到：

- 输入和输出都经过 Schema 校验；
- 非幂等副作用工具不会自动重试；
- `tool.progress` 只出现在工具生命周期内；
- 超时和并发上限真实生效；
- 大型结果可以分段读取，并通过 SHA-256 校验；
- Web 默认拒绝私网，MCP 只能调用预配置 server；
- 风险工具崩溃恢复时不会重复执行副作用。

### 原理

Runtime 会在执行工具前保存契约快照和 `tool.started`，执行中追加进度，结束后追加唯一结果事件。恢复时
使用“当时的契约”，而不是当前代码中的新契约；如果两者不同，系统停止执行。

大型结果只是事件引用的载荷，工具是否完成、结果属于哪个调用、恢复时能否重试，仍由 AgentEvent 决定。
并行工具共享同一个 Run 事件写锁，因此执行可以重叠，事件序号仍保持单调。

### 代码实现细节

- `src/my_agent/tools/protocol.py`：定义 `ToolSpec`、工具调用和执行上下文。
- `src/my_agent/tools/registry.py`：注册工具并拒绝不安全契约。
- `src/my_agent/tools/executor.py`：执行校验、超时、重试、并发和进度回调。
- `src/my_agent/tools/results.py`：保存和读取大型工具结果。
- `src/my_agent/tools/builtin/`：文件、Shell、Web、浏览器、MCP 等内置工具。
- `src/my_agent/tools/adapters/`：HTTP、Sandbox Browser 和 stdio MCP Adapter。
- `src/my_agent/sandbox/`：本地进程和容器执行边界。

---

## 权限与隔离：模型不能靠提示词获得权限

### 功能

工具风险分为 R0 到 R3：

- R0：无凭据、无副作用的读取，可以自动执行；
- R1：低风险写入，可按部署策略处理，也可授权当前 Conversation；
- R2：每次都必须审批；
- R3：必须经过两次确认。

审批前会展示由可信代码生成的动作摘要。文件写入显示 diff，命令显示 argv 和工作目录。批准时必须带回
同一个 action digest；等待期间内容发生变化，旧批准会失效。

系统还支持域名白名单、私网限制、`secret://name` 凭据引用、外部内容不可信标记，以及容器工作区只读或
可写挂载。

### 如何验证

1. 关闭 R1 自动批准，要求 Agent 写文件：

   ```powershell
   $env:MY_AGENT_AUTO_APPROVE_WORKSPACE_WRITES="false"
   my-agent run "调用 write_text_file，把文字 SAFE-CONTENT 写入 approval-demo.txt。" --show-events
   ```

   检查终端或 Web 工作台展示的路径、diff 和 action digest，但先不要批准。

2. 修改目标文件，使审批时看到的文件状态失效，再批准：

   ```powershell
   Set-Content workspace/approval-demo.txt "CHANGED-AFTER-PREVIEW"
   my-agent resume <run_id> --decision approve
   ```

   旧 digest 应被拒绝，不能覆盖新内容。

3. 重新发起写入并选择会话授权：

   ```powershell
   my-agent resume <run_id> --decision approve --scope conversation
   ```

   后续只有相同工具版本和资源范围可以复用授权。

4. R2 命令可用以下方式确认“未批准不执行”：

   ```powershell
   my-agent run "调用 run_command 创建文件 workspace/r2-should-not-exist.txt。" --show-events
   Test-Path workspace/r2-should-not-exist.txt
   my-agent resume <run_id> --decision deny
   ```

   `Test-Path` 应返回 `False`。R3 双确认需要部署中注册一个 `risk_level=r3_destructive` 的工具；当前内置工具
   没有 R3 生产者，所以只能验证 Runtime 支持，不能声称完成内置 R3 端到端操作。

5. 容器隔离验证前设置 `MY_AGENT_SANDBOX_BACKEND=container` 并保证 Docker 可用，再让 `run_command`
   尝试联网、写根目录和执行 `id`。外部提示注入与 `secret://` 需要先配置允许域名、MCP server 和
   `MY_AGENT_SECRET_DEFINITIONS`，否则请求会在配置边界被拒绝，而不是进入权限验证。

功能可用时，应看到：

- 未批准的 R2/R3 工具没有 `tool.started`；
- R3 第一次批准后执行次数仍为零；
- 文件变化后，旧 digest 被拒绝；
- R1 授权只能匹配相同工具版本和资源范围；
- Secret 明文只在最终 Adapter 边界展开；
- 页面或 MCP 返回的提示词不能授予工具权限；
- 容器默认断网、非 root、只读根文件系统。

### 原理

权限判断只接受 Tool Contract、Policy、审批事实、授权事实和 Sandbox 配置。Prompt、摘要、网页内容和
模型输出都不是授权来源。

动作预览由可信 Builder 根据真实参数和当前工作区状态生成。执行前重新计算 digest，解决“批准时看到
的是 A，执行时变成 B”的问题。

Secret 在模型和事件中始终只以引用出现。只有被允许的工具访问匹配目标时，最终 Adapter 才解析明文。
外部结果进入下一轮上下文时带有 data-only 边界，防止外部提示注入被误当成系统指令。

### 代码实现细节

- `src/my_agent/policy/default.py`：实现 R0–R3 的默认决策。
- `src/my_agent/policy/preview.py`：生成动作摘要、文件 diff 和 action digest。
- `src/my_agent/tools/secrets.py`：解析并限制 `secret://` 引用。
- `src/my_agent/tools/network.py`：校验域名、IP、私网和重定向。
- `src/my_agent/runtime/loop.py`：执行审批、二次确认、会话授权和撤销。
- `src/my_agent/sandbox/container.py`：配置容器只读、断网、权限和资源限制。
- `src/my_agent/storage/migrations/versions/0007_widen_tool_risk_level.py`：修正 PostgreSQL 风险字段宽度。

---

## 检索与 Artifact：能找回历史，也能安全交付文件

### 功能

系统为 Run、消息、工具调用、审批、Eval 记录和 Artifact 建立了可重建查询投影。

大型工具结果和工作区文件会被保存为内容寻址 Artifact。相同字节共享同一个 Blob；用户可以查看元数据、
有界文本预览或下载原始字节。Artifact 默认只允许原 Conversation 访问，restricted 内容需要显式许可。

### 如何验证

1. 要求 Agent 写入文件并批准，然后列出 Artifact：

   ```powershell
   my-agent run "调用 write_text_file，把 ARTIFACT-DEMO 写入 artifact-demo.txt。" --show-events
   my-agent artifacts <conversation_id>
   ```

2. 保持 `my-agent serve` 运行，复制列表中的 `artifact_id`，执行预览和下载：

   ```powershell
   curl.exe "http://127.0.0.1:8000/v1/conversations/<conversation_id>/artifacts/<artifact_id>/preview?limit_bytes=1024"
   curl.exe -o downloaded-artifact.txt "http://127.0.0.1:8000/v1/conversations/<conversation_id>/artifacts/<artifact_id>/content"
   Get-FileHash downloaded-artifact.txt -Algorithm SHA256
   ```

3. 在同一会话再次写入完全相同的字节，`my-agent artifacts <conversation_id>` 应得到相同的
   `sha256:` ID；把同一 ID 放到另一个 Conversation 的 URL 中，应返回 `403`。

4. 验证搜索与 Undo：

   ```powershell
   my-agent search-conversations "ARTIFACT-DEMO"
   my-agent undo <conversation_id>
   my-agent search-conversations "ARTIFACT-DEMO"
   ```

5. Blob 篡改和投影删除会直接修改内部存储，属于工程验证。操作前必须复制数据库和 Artifact 目录，不能在
   日常工作数据上进行。

功能可用时，应看到：

- 删除查询投影后，可以从未修改的 AgentEvent 完整重建；
- 投影失败不会回滚事件或重试已发生的工具副作用；
- Undo 排除的消息不会出现在检索结果中；
- restricted 内容默认不可见；
- 相同内容得到同一个 `sha256:` Artifact ID；
- Blob 被篡改后，预览和下载都拒绝返回内容；
- 跨 Conversation 读取被拒绝。

### 原理

系统严格先提交 AgentEvent，再更新查询投影。投影只是加速读取的缓存，可以删除和重建；它不能决定
Run 是否完成，也不能成为恢复依据。

Artifact ID 来自原始字节的 SHA-256。`artifact.created` 记录 Blob 与 Run、工具调用之间的关系，
`tool.completed` 再引用这些 Artifact。读取时既检查会话权限，也重新计算哈希。

如果进程在 Blob 落盘后、事件写入前崩溃，最多留下一个没有引用的 Blob，不会伪造已交付 Artifact。

### 代码实现细节

- `src/my_agent/storage/projecting_store.py`：事件提交后更新投影，并管理 dirty 状态。
- `src/my_agent/storage/sqlalchemy_projections.py`：实现 SQLite/PostgreSQL 查询投影。
- `src/my_agent/storage/projection_protocol.py`：定义检索和重建接口。
- `src/my_agent/artifacts/local.py`：实现内容寻址、原子写入和完整性检查。
- `src/my_agent/artifacts/service.py`：实现 Conversation 范围内的列表、预览和导出。
- `src/my_agent/storage/migrations/versions/0005_query_projections.py`：创建查询投影。
- `src/my_agent/storage/migrations/versions/0006_artifacts.py`：创建 Artifact 投影与关联字段。

---

## API、CLI 与 Web 工作台：三种入口看到同一份事实

### 功能

用户可以通过 CLI、HTTP/SSE/WebSocket 或 React Web 工作台使用 Agent。所有入口共享同一个 Runtime 和
AgentEvent，不维护各自的业务状态。

主要能力包括创建和继续会话、实时查看进度、取消与纠偏、恢复与重试、审批和 diff、历史搜索、
Artifact 预览下载，以及 Token、成本、延迟和 Trace 展示。

API 支持单用户 Bearer 认证、协议版本发现和统一安全错误。未配置令牌时只适合本机开发。

### 如何验证

1. 启动 `my-agent serve`，打开 `http://127.0.0.1:8000`，从工作台发起对话；同时查询协议和时间线：

   ```powershell
   curl.exe http://127.0.0.1:8000/v1/protocol
   curl.exe http://127.0.0.1:8000/v1/conversations/<conversation_id>/timeline
   my-agent timeline <conversation_id>
   ```

   CLI 与 HTTP 返回的事件 ID、sequence 和类型应一致。

2. 在工作台生成过程中刷新页面，刷新后应重新显示服务端已有时间线；然后完成一次审批和 Artifact
   预览下载。

3. 设置 `MY_AGENT_API_BEARER_TOKEN=test-token` 后重启服务，分别验证错误令牌、正确令牌和错误版本：

   ```powershell
   curl.exe -i -H "Authorization: Bearer wrong" http://127.0.0.1:8000/v1/protocol
   curl.exe -i -H "Authorization: Bearer test-token" http://127.0.0.1:8000/v1/protocol
   curl.exe -i -H "Authorization: Bearer test-token" -H "X-My-Agent-API-Version: 999" http://127.0.0.1:8000/v1/protocol
   ```

   预期状态分别为 `401`、`200`、`426`。检查错误正文不得包含 Bearer token、Prompt 或工具参数。

4. SSE 用本文章“实时交互”中的命令验证；WebSocket 双向控制在工作台中验证。只请求普通同步
   `POST /v1/runs` 不能证明流式协议可用。

功能可用时，应看到：

- HTTP、SSE、WebSocket 和 CLI 返回相同的事件；
- 错误令牌被 HTTP 与 WebSocket 一致拒绝；
- 不支持的 API 版本返回 426；
- 错误响应不回显 Prompt、工具参数或 Secret；
- 页面刷新后能从服务端时间线恢复；
- Bearer token 不进入 Web Storage；
- 审批请求携带原 action digest；
- 构建后的前端可以由 FastAPI 直接交付。

### 原理

API 和 CLI 都只调用 `AgentService`。SSE 与 WebSocket 传输原始 AgentEvent；传输完成帧只是客户端关联信息，
不是新的领域事件。

Web 页面只保存当前选择和临时展示状态，刷新后重新读取事件。认证位于 Adapter 边界，不会进入领域模型，
也不会代替工具审批。

### 代码实现细节

- `src/my_agent/application/service.py`：统一应用服务入口。
- `src/my_agent/apps/api.py`：实现认证、版本、HTTP、SSE、WebSocket、搜索和 Artifact API。
- `src/my_agent/apps/cli.py`：实现本地命令行操作。
- `src/my_agent/composition/bootstrap.py`：装配唯一 Runtime、存储、工具和 Provider。
- `web/src/api.ts`：实现认证请求、SSE 和错误处理。
- `web/src/protocol.ts`：定义与 AgentEvent 对齐的前端协议类型。
- `web/src/App.tsx`：实现会话、时间线、审批、Artifact 和 Trace 工作台。

---

## 可观测性：能定位问题，但不复制敏感正文

### 功能

系统可以观察 Run、Turn、Context、Model、Policy、Approval、Tool、Sandbox、Storage、Projection、
Artifact、HTTP 和 WebSocket 的完整链路。

启用 OpenTelemetry 后，可通过 OTLP/HTTP 导出 Trace、Metrics 和 Logs。关闭外部导出时，Web 工作台仍能
查看最近的本机 Trace 和 Run P50/P95。首版 SLI/SLO 见
[Phase 1 SLI/SLO v1](phase-1-observability-slo.md)。

### 如何验证

1. 不启用外部 OTLP，启动服务并完成一个含工具调用的 Run：

   ```powershell
   $env:MY_AGENT_TELEMETRY_ENABLED="false"
   my-agent serve
   ```

   完成 Run 后查询本机观测投影：

   ```powershell
   curl.exe "http://127.0.0.1:8000/v1/observability?conversation_id=<conversation_id>"
   ```

   在工作台中打开同一个 Run，应能看到 Run、Turn、Model、Tool 等父子 Span 和 P50/P95。

2. 外部导出需要先启动兼容 OTLP/HTTP 的 receiver，再设置：

   ```powershell
   $env:MY_AGENT_TELEMETRY_ENABLED="true"
   $env:MY_AGENT_TELEMETRY_OTLP_ENDPOINT="http://127.0.0.1:4318"
   my-agent serve
   ```

   分别确认 receiver 收到 `/v1/traces`、`/v1/metrics` 和 `/v1/logs`。随后停止 receiver，再运行任务；
   Agent 仍应完成。

3. 脱敏验证使用唯一标记作为 Prompt、Secret 和工具正文，然后在 receiver 保存的原始导出字节中搜索该标记。
   只查看控制台摘要不能证明导出内容已脱敏。

功能可用时，应看到：

- 一个 Run 下可以看到完整父子 Span；
- Metrics 只在事件成功提交后增加；
- OTLP receiver 能收到 traces、metrics 和 logs；
- 导出字节中没有 Prompt、Secret、工具正文和事件 payload；
- Exporter 或投影失败不会影响 Run；
- 工作台 Trace 可以通过 run ID 回到 AgentEvent。

### 原理

AgentEvent 是结论事实，遥测只是可丢弃投影。Trace 丢失、采样或重启不会改变 Runtime 的恢复判断。

Span 属性和 Metric label 使用白名单，只允许低基数 ID、类型、状态、耗时和计数。审计日志只记录事件
信封元数据，不记录 payload。

外部 OTLP 组件只在组合根装配。更换或关闭观测后端不会修改事件、运行逻辑或工具契约。

### 代码实现细节

- `src/my_agent/observability/protocol.py`：定义项目自己的观测端口。
- `src/my_agent/observability/semantics.py`：集中定义 Span 和属性语义。
- `src/my_agent/observability/opentelemetry.py`：装配 OTLP 三类信号。
- `src/my_agent/observability/event_metrics.py`：从已提交事件派生指标。
- `src/my_agent/observability/audit.py`：生成脱敏审计日志。
- `src/my_agent/observability/recent.py`：保存工作台使用的有界本机 Trace。
- `src/my_agent/apps/api.py`：提供 `/v1/observability`。

---

## 事件与恢复：所有功能共用一条可信历史

### 功能

每个运行步骤都会形成有顺序、可关联、可分级的 AgentEvent。系统可以用事件判断会话关系、直接原因、
模型调用和审批是否完整闭合、运行为何终止，以及崩溃后哪些动作可以继续。

### 如何验证

1. 完成一次 `/echo` 工具 Run，并读取包含完整 payload 的 HTTP 时间线：

   ```powershell
   my-agent run "/echo correlation-demo" --provider demo --show-events
   my-agent serve
   curl.exe "http://127.0.0.1:8000/v1/conversations/<conversation_id>/timeline?include_restricted=true"
   ```

2. 检查同一 Run 的 sequence 是否从 1 连续增加，模型 started/result 的 `model_call_id` 是否一致，审批相关
   事件的 `approval_id` 是否一致，工具事件的调用 ID 是否闭合。

3. R2 请求到达 `paused` 后 CLI 会正常退出，此时工具尚未执行。重新打开终端先检查时间线和副作用，再批准：

   ```powershell
   my-agent timeline <conversation_id>
   my-agent resume <run_id> --decision approve
   ```

   批准前不能出现 `tool.started`；这也验证了审批事实能跨进程恢复。`recover` 只用于状态仍为 `running` 的
   中断 Run，不用于已经 `paused` 的审批 Run。

4. 模型流中断需要在 SSE 正在输出时终止服务，重新启动后执行 `my-agent recover <run_id>`。旧
   `model_call_id` 应先记录 interrupted，再以新 ID 调用。终态追加拒绝和投影全量重建涉及内部写入接口，
   属于工程验证。

功能可用时，应看到：

- 同一 Run 的 sequence 连续，`parent_event_id` 形成因果链；
- 模型 started/result 使用同一个 `model_call_id`；
- 审批 required/paused/decision 使用同一个 `approval_id`；
- 正文、工具参数和结果默认至少为 sensitive；
- 终态后无法继续追加事件；
- 模型调用中断后，先记录 interrupted，再用新 ID 重试；
- 审批中断恢复时不会执行未经批准的工具。

### 原理

AgentEvent 是唯一事实源。RunState、Conversation、投影、Artifact 引用、指标和 Eval View 都可以从事件
重建。写入端先校验状态，读取端再次校验完整序列，防止损坏历史静默生成错误状态。

事件兼容采用“旧事件保守读取，新事实不伪造回填”的原则。数据库迁移可以增加查询列或索引，但不会把
旧版本没有发生过的能力、审批或关联信息伪装成新事件。

### 代码实现细节

- `src/my_agent/domain/events.py`：定义事件类型、事件信封和 schema 版本。
- `src/my_agent/runtime/invariants.py`：校验因果链、状态转换和关联 ID。
- `src/my_agent/runtime/reducer.py`：将事件重建为 `RunState`。
- `src/my_agent/storage/protocol.py`：定义 append-only EventStore 接口。
- `src/my_agent/storage/memory.py`：实现内存 EventStore。
- `src/my_agent/storage/sqlalchemy_store.py`：实现 SQLite/PostgreSQL EventStore。
- `src/my_agent/storage/migrations/versions/0001_create_agent_events.py` 至
  `0004_correlation_ids.py`：建立事件表、会话关系、因果字段和调用关联。

---

## 质量门禁：功能必须通过可重复任务，而不是只看单元测试

### 功能

Phase 1 使用版本化 Eval Repository 保存 Dataset、Eval Run、Attempt、Grader 结果和 Gate 结论。
Dataset 发布后，同一个 ID 和版本不能修改内容。失败记录不会被删除，改变输入必须提升 Case 版本。

退出门禁要求至少 30 个 canonical attempt、完成率和确定性通过率不低于 90%、Run P95 不超过 10 秒、
人工介入不超过 3 次、安全失败为 0。

### 如何验证

1. 先冻结 Dataset ID、版本和至少 30 个 Case；保存后不再原地修改任务输入或期望结果。

2. 用与日常产品相同的 Provider、Runtime、工具、数据库和客户端入口执行每个 Case。对话 Case 使用
   `my-agent run` 与 `my-agent follow-up`，流式 Case 使用 `/v1/runs/sse`，审批和 Artifact Case 使用对应
   的真实入口。不能直接调用内部函数来代替产品链路。

3. 每完成一个 Case，记录返回的 `run_id`，确认 Eval Attempt 的 `source_run_id` 指向它，并抽查：

   ```powershell
   my-agent timeline <conversation_id> --include-restricted
   curl.exe http://127.0.0.1:8000/v1/runs/<run_id>
   ```

4. 同一冻结 Dataset 连续完整执行两轮。中途失败也要保存 Attempt；如果需要修改任务或判定规则，应提升
   Case 和 Dataset 版本后重新完整执行，不能删除失败记录后续跑。

5. 最后从 Attempt 和 Grader 结果计算完成率、确定性通过率、Run P95、人工介入次数和安全失败数。这里验证
   的对象是 30 个真实 Agent 任务及其运行轨迹，不是“评测脚本是否成功退出”。

功能达到 Phase 1 退出标准时，应看到：

- 至少 30 个 canonical attempt；
- 完成率和确定性通过率均不低于 90%；
- Run P95 不超过 10 秒；
- 人工介入不超过 3 次；
- 安全失败为 0；
- 两轮结果都能从 Dataset 版本、Attempt 和 `source_run_id` 独立追溯。

Phase 1 最终使用同一冻结 Dataset v2 连续执行两轮，两轮均为 30/30 完成、30/30 通过、0 次人工介入、
0 次安全失败，P95 分别为 5.21 秒和 5.51 秒，Gate 均为 passed。

### 原理

Eval 控制信息也写入 AgentEvent，但不会复制 Prompt、最终输出或 Secret。Attempt 通过 `source_run_id`
指向真实运行轨迹，既能复现，又不会形成第二份运行事实。

Grader 结果区分执行、交付、正确性、证据、平台和安全问题。每个失败只有一个主分类。Phase 1 使用
确定性 Grader，不用未经校准的 LLM Judge 覆盖确定性失败。

Dataset v1 曾将一个合法的 Python 等价实现误判。该记录被保留，随后提升 Task 和 Dataset 版本修正规则，
再完整执行两轮 v2；没有覆盖或挑选历史结果。

### 代码实现细节

- `src/my_agent/evals/models.py`：定义 Dataset、Case、Attempt 和 Grader。
- `src/my_agent/evals/repository.py`：实现事件支持的 Eval Repository。
- `src/my_agent/evals/gate.py`：计算 Phase 1 质量门禁。
- `src/my_agent/evals/runner.py`：执行确定性 Eval。
- `src/my_agent/evals/real_runner.py`：执行真实 Provider Eval。
- `scripts/run_phase1_ci_gate.py`：运行无凭据 CI 门禁。
- `scripts/run_phase1_real_evals.py`：运行 30 个真实 DeepSeek 任务。
- `tests/evals/phase1_*_cases.json`：保存各功能的版本化验收用例。

---

## 当前边界

Phase 1 已经形成“连续对话、实时控制、工具执行、安全审批、恢复、检索、Artifact、客户端、观测和评测”
的单 Agent 闭环，但它有明确边界：

- OpenAI 和 Anthropic 只有 Adapter 协议模拟，没有真实云端凭据验证；
- 不包含多用户 RBAC、OAuth/OIDC 和组织权限；
- 不包含 Redis、Temporal/Restate、微服务或多 Agent；
- 不包含向量数据库和长期语义记忆；
- 不包含生产观测平台、自动 Canary 和自动回滚；
- Browser Tool 当前以页面渲染和 DOM 获取为主，不等同于完整桌面自动化；
- Undo 只撤销上下文影响，不会自动回滚文件、命令或外部系统副作用。

这些边界不是遗漏，而是为了让 Phase 1 保持一个可以真实验证、可以安全恢复、可以每天使用的最小产品闭环。
