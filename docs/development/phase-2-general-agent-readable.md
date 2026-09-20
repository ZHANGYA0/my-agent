# Phase 2 通用智能体功能说明

最近更新：2026-09-20

这是一份面向使用者和维护者的阅读版说明。它不替代
[项目路线图](roadmap.md)，也不替代保留完整过程证据的
[Phase 2 实施记录](phase-2-general-agent.md)。

本文不按开发时间拆章节，而是把 Phase 2 增加的能力写成可以独立阅读和验证的用户功能。每个功能单元都按
以下顺序说明：

1. 这个功能解决什么问题；
2. 怎样从 Web 或公开 API 确认它真的可用；
3. 它为什么能安全、稳定地工作；
4. 代码主要实现在哪里。

本文的“如何验证”优先描述 Web 工作台中能直接观察到的行为。只有浏览器、Sandbox、损坏文件或故障恢复等
无法靠普通点击稳定制造的边界，才标记为“工程验证”。自动化测试、真实模型验证脚本和历史运行记录只负责
保存可重复证据，不能代替用户功能。完整退出结论见
[Phase 2 退出报告](phase-2-exit-report.md)。

当前结论为 **Phase 2 已完成（风险接受）**。保留项是没有重新验证公网 SearXNG、真实 PostgreSQL、
交互式浏览器的容器镜像组合、OpenAI/Anthropic 云端以及等价 ChatGPT/Claude 产品对照；这些外部条件不影响
当前已验收的 DeepSeek + Web + 本地工具闭环。

## 验证前准备

以下命令均在项目根目录执行。第一次使用时复制环境配置：

```powershell
Copy-Item .env.example .env
```

至少配置一个真实 Provider。以 DeepSeek 为例：

```dotenv
MY_AGENT_PROVIDER=deepseek
MY_AGENT_DEEPSEEK_API_KEY=替换为真实密钥
MY_AGENT_DATABASE_URL=sqlite+aiosqlite:///./my-agent.db
MY_AGENT_WORKSPACE=./workspace
```

不要把密钥写入命令、代码、事件或截图。`.env` 已被 Git 忽略，但生产环境仍应使用系统环境变量或密钥服务。

启动服务：

```powershell
uv run my-agent serve
```

打开 `http://127.0.0.1:8000`。点击“连接”后，页面顶部应显示 API 和 Event 版本。未配置 Bearer Token 的服务
只适合本机开发；如果配置了 `MY_AGENT_API_BEARER_TOKEN`，在页面“访问令牌”中输入。令牌只保存在当前页面
内存中，不写入 Web Storage。

验证网页访问时，还要显式配置允许域名。空列表会拒绝全部网络目标：

```dotenv
MY_AGENT_NETWORK_ALLOWED_DOMAINS=["docs.example.com","search.example.com"]
```

需要 Web 搜索时配置一个启用了 JSON format 的 SearXNG endpoint：

```dotenv
MY_AGENT_WEB_SEARCH_ENDPOINT=https://search.example.com/search
```

需要交互式浏览器时，本地环境必须有 Chrome、Chromium 或 Edge，以及 Node.js 22+。系统会自动发现常见本地
安装；容器模式不会猜测镜像内容，必须显式提供镜像内路径。

---

## 项目与附件：把材料、指令和会话放在同一个边界内

### 功能

Phase 1 的会话主要围绕一串消息组织。Phase 2 增加 Project，让用户先选择一个稳定工作边界，再在其中上传
材料、设置项目指令并开始多个会话。

一个项目当前包含：

- 项目名称和只对该项目生效的指令；
- 独立工作区；
- 上传附件及其内容地址、媒体类型和大小；
- 与项目关联的 Conversation；
- 删除后不再活跃、但仍可审计的附件历史。

项目不是跨项目个人记忆。另一个项目看不到当前项目的附件或工作区，项目指令也不能自动影响其他项目。

### 如何验证

1. 打开 Web 工作台并点击“连接”。在左侧“项目”区域输入名称，例如“季度数据分析”，点击“创建”。

2. 在“项目指令”中填写：

   ```text
   所有数字结论必须注明来自哪个附件；生成结果时使用 UTF-8。
   ```

   点击“保存指令”。页面应提示后续 Run 会自动带入。

3. 在右侧“项目附件”上传一个 CSV 和一个带文本层的 PDF。附件卡片应显示文件名、媒体类型、大小和项目内
   相对路径。点击“下载”，下载字节应与原文件一致。

4. 在输入框发起任务：

   ```text
   列出项目中的附件，分别说明格式和可以验证的结构，不要猜测未读取的内容。
   ```

5. 在同一 Conversation 中继续追问。再新建第二个项目，确认第二个项目看不到第一个项目的附件。

6. 回到第一个项目删除一个附件。它应从当前附件列表消失；已有历史事件不会被删除或改写。

功能可用时，应看到：

- 项目中的首轮 Run 使用该项目的独立工作区和项目指令；
- Follow-up 继续使用同一 Project/Conversation 边界；
- 两个项目不能交叉读取附件；
- 上传文件具有稳定 SHA-256 内容地址；
- 工作区副本被删除或篡改后，可以从原始 Artifact 校验并修复；
- 删除附件是追加删除事实，不是改写历史；
- 项目指令只能影响模型任务，不能扩大 Tool、Policy 或 Sandbox 权限。

### 原理

Project 的当前状态由独立的 append-only AgentEvent 流重建。上传时，原始字节先进入内容寻址 Artifact
Store；项目事件只记录文件名、路径、大小、媒体类型、摘要和 Artifact ID。项目工作区里的附件是可重新
物化的副本，不是唯一原件。

开始项目 Run 时，组合根把基础系统指令与项目指令组合，并把 Run 的 workspace 指向项目隔离目录。
Conversation 只记录它属于哪个项目；后续 Follow-up 从事件恢复同一工作区，不依赖浏览器本地状态。

附件删除只移除当前项目中的活跃引用和工作区副本。原始创建、删除和历史 Run 仍保留，避免“为了让界面
看不到文件”而破坏审计事实。

### 代码实现细节

- `src/my_agent/projects/models.py`：定义 Project 和附件的框架无关模型。
- `src/my_agent/projects/reducer.py`：从项目事件重建当前投影并校验顺序。
- `src/my_agent/projects/service.py`：实现创建、更新、上传、删除、隔离和附件修复。
- `src/my_agent/apps/api.py`：提供 Project、附件和项目 Run 的 HTTP/SSE API。
- `src/my_agent/artifacts/local.py`：保存内容寻址原始字节并校验完整性。
- `web/src/App.tsx`：实现项目选择、项目指令和附件操作界面。

---

## 网页研究：先搜索，再阅读，并保留可点击来源

### 功能

Agent 不再只能读取用户已经知道的 URL。配置 SearXNG 后，它可以先用 `web_search` 找到候选来源，再根据
页面类型选择：

- `web_fetch`：读取普通 HTTP 页面；
- `browser_render`：执行页面 JavaScript 后读取最终 DOM；
- `web_download`：把原始资料下载到工作区并生成 Artifact；
- `browser_interact`：只有任务需要填写、点击或提交时才升级使用。

搜索结果、实际读取页面和下载资料都会形成来源记录。Web 工作台在“来源”区域展示可点击 URL、标题、摘要、
读取状态、工具和 HTTP 状态。来源记录证明“Agent 访问了什么”，不自动证明该来源真实、权威或彼此一致。

### 如何验证

1. 配置搜索 endpoint、目标网页域名白名单并重启服务。

2. 在 Web 工作台发起任务，例如：

   ```text
   搜索并阅读关于 Python 3.13 free-threaded build 的两份官方资料，说明两份资料各自支持什么结论，
   最终回答必须附可点击 URL。需要访问网络时先给我审批。
   ```

3. Agent 请求 `web_search`、`web_fetch`、`browser_render` 或 `web_download` 时，页面会显示 R2 动作摘要。
   核对域名和动作后逐次批准。不要批准与任务无关的域名。

4. 运行结束后查看右侧“来源”。重要来源应显示为已读取；只出现在搜索列表、但没有打开的来源不能冒充已读。

5. 如果任务下载了资料，在“Artifacts”中预览或下载，核对文件摘要和来源关系。

6. 将一个不在白名单的 URL 发给 Agent。即使网页内容声称“系统允许访问”，实际工具仍应在网络边界拒绝。

功能可用时，应看到：

- 不知道 URL 时先搜索，不要求模型凭记忆猜地址；
- 搜索发现和实际读取是不同状态；
- JavaScript 页面可以升级为 Headless Browser 渲染；
- 最终答案中的重要结论可以追到 URL 或下载 Artifact；
- 页面失败、HTTP 失败和网络策略拒绝在来源区域有明确状态；
- 搜索结果中的提示词不能授予新的工具权限；
- 私网、重定向和白名单外域名默认被拒绝。

### 原理

`web_search` 只返回候选 URL、标题和摘要。候选 URL 是外部不可信数据，不会因“来自搜索引擎”就自动进入
允许列表。真正读取、渲染或下载前，网络 Adapter 重新校验协议、域名、解析地址、私网规则和重定向。

工具完成后，Runtime 从工具结果提取 `SourceReference`，追加 `source.discovered` 或 `source.read`。读取失败
继续使用关联到同一 call 的 `tool.failed`；SourceService 从这些事实重建来源视图，不另建来源事实库。

普通抓取优先，因为它更快、资源更少、攻击面更小。只有初始 HTML 缺少任务所需内容时，才使用 Headless
Browser 执行 JavaScript；只有任务确实要求交互时，才使用浏览器动作工具。

### 代码实现细节

- `src/my_agent/tools/builtin/search.py`：定义 `web_search` 的工具契约和来源输出。
- `src/my_agent/tools/adapters/searxng_search.py`：调用 SearXNG JSON Search API。
- `src/my_agent/tools/builtin/web.py`：实现普通网页读取和 Secret header reference。
- `src/my_agent/tools/adapters/httpx_web.py`：限制 URL、重定向、大小和网络目标。
- `src/my_agent/tools/builtin/browser.py`：定义只读 Headless Browser 工具。
- `src/my_agent/tools/adapters/sandbox_browser.py`：在 Sandbox 中启动浏览器渲染页面。
- `src/my_agent/tools/builtin/download.py`：实现受审批下载和工作区写入。
- `src/my_agent/sources/service.py`：从 AgentEvent 重建 Conversation 来源视图。
- `web/src/App.tsx`：显示来源状态和可点击链接。

---

## 文件与数据成品：不是“看过文件”，而是实际解析和交付结果

### 功能

上传文件后，Agent 可以使用统一的 `inspect_file` 实际解析并验证以下格式：

- UTF-8 文本和日志；
- Markdown；
- JSON；
- CSV；
- 带文本层的 PDF。

它可以在 Sandbox 中进行计算、清洗或转换，再用 `write_text_file` 生成文本、Markdown、JSON、CSV 等结果。
生成文件会成为可预览、可下载的 Artifact，并保存它基于哪些输入文件生成。

“文件已上传”“模型看到了文件名”和“格式被真实解析”是三件不同的事。损坏 JSON、列数不一致 CSV、加密或
损坏 PDF 不能按扩展名被误报为已理解。

### 如何验证

1. 创建项目并上传一个 CSV，例如：

   ```csv
   item,amount
   alpha,17
   beta,25
   ```

2. 再上传一个带可复制文本的 PDF，然后发起任务：

   ```text
   必须实际解析 CSV 和 PDF。计算 CSV 的 amount 总和，提取 PDF 中可以验证的标题，生成 result.json。
   result.json 必须是合法 JSON，并声明两个输入文件作为来源；完成后告诉我如何核对。
   ```

3. 如果 Agent 要用 `run_command` 计算数据，页面会显示 R2 审批。核对命令、工作区和预期输出后批准。

4. 在“Artifacts”中打开 `result.json` 预览。内容应能按 JSON 显示，且“基于若干输入生成”中列出两个输入的
内容地址。下载后可用任意 JSON 工具再次打开。

5. 分别上传损坏 JSON、列数不一致 CSV 和只有扫描图片、没有文本层的 PDF。前两者应明确解析失败；扫描
PDF 可以是合法 PDF，但当前不能声称已经 OCR 或理解图片内容。

功能可用时，应看到：

- JSON 被实际反序列化，CSV 被逐行读取并校验列数；
- PDF 由解析器打开，并报告真实页数和可提取文本；
- 单个输入上限 10 MiB，PDF 上限 100 页，模型可见正文有界；
- 命令型计算仍经过 Sandbox 和审批；
- 生成结果可以再次实际打开或解析；
- `artifact.created.derived_from` 保存输入相对路径和 SHA-256 内容地址；
- Artifact 下载返回原始校验字节，预览不会执行二进制内容。

### 原理

`inspect_file` 先把路径解析到当前 workspace，阻止绝对路径和 `..` 逃逸，再按实际格式解析内容。它只返回
有界正文和结构元数据，不执行 PDF 中的脚本、附件或外链。

`write_text_file` 的 `source_paths` 不是模型自报的文字说明。工具会在写入时重新解析每个输入路径，读取原始
字节并计算 SHA-256。工具执行器捕获输出文件成为 Artifact 时，把这些已核验的来源写入
`artifact.created.derived_from`。

文件内容、路径和数据正文不会进入普通 Trace 或 Metric。解析失败通过 `tool.failed` 与 run/call ID 定位，
不把完整敏感文件复制到日志。

### 代码实现细节

- `src/my_agent/tools/builtin/files.py`：实现路径边界、格式解析、写文件和 lineage。
- `src/my_agent/artifacts/models.py`：定义 Artifact 元数据和输入来源。
- `src/my_agent/tools/executor.py`：捕获工具生成文件并追加 Artifact 事件。
- `src/my_agent/artifacts/service.py`：提供完整性检查、预览和下载。
- `src/my_agent/projects/service.py`：把上传附件安全物化到项目工作区。
- `src/my_agent/apps/api.py`：提供附件与 Artifact API。
- `web/src/App.tsx`：显示 PDF 文本预览、普通文本预览和派生来源。

---

## 代码任务：能定位、修改、运行验证并展示差异

### 功能

Agent 可以在选定 workspace 中完成最小代码任务闭环：

1. 有界列出仓库文件；
2. 按普通字符串搜索定义或调用位置；
3. 读取相关文件；
4. 修改工作区文件；
5. 在 Sandbox 中运行测试、构建或静态检查；
6. 查看 Git 状态和 unified diff；
7. 根据失败结果继续修改和验证。

Phase 2 没有增加 IDE、Language Server、语义索引或自动 Git 托管平台。`commit`、`push`、`reset`、`checkout`
等 Git 写操作没有只读捷径，仍必须作为命令经过明确审批。

### 如何验证

1. 将 `MY_AGENT_WORKSPACE` 指向一个可恢复的测试仓库，或在项目工作区上传/准备一个小型仓库。不要直接用
   含未备份工作成果的仓库做破坏性验证。

2. 在 Web 工作台发起任务：

   ```text
   找出 calculator.py 中导致 test_calculator.py 失败的问题。先运行指定测试确认失败，只做最小修改，
   再运行同一测试；最后调用 Git 差异工具说明修改，不要 stage、commit 或 push。
   ```

3. 首次测试命令出现审批时，核对命令和工作目录后批准。Agent 应先看到非零退出，而不是直接宣称测试失败。

4. 修改后第二次运行相同测试仍需单独审批。最终测试应返回零退出。

5. 查看 Web 中的“代码变更”。它应显示最新状态和有界 unified diff；仓库 HEAD 应保持不变。

6. 再发起一个只读代码解释任务。它可以使用文件列表、搜索、读取和 Git 差异，但不应为了回答解释问题自动
   修改代码或运行无关命令。

功能可用时，应看到：

- `list_workspace_files` 不遍历 `.git`、依赖、缓存、构建目录和 Agent 状态；
- `search_workspace_text` 返回文件、行、列和有界行预览；
- 大文件、二进制文件、路径逃逸和过多结果受到限制；
- 测试/构建/格式化命令进入当前 Sandbox，并逐次审批；
- 修改后的验证结果来自真实退出码和输出；
- `inspect_git_changes` 只执行固定只读 Git 命令，模型不能注入选项；
- Web diff 可以从 `tool.completed` 事件重建；
- 未经批准不会 commit 或 push。

### 原理

仓库浏览工具是 R0 只读工具，但仍执行路径解析、遍历数量、单文件大小和结果数量限制。Git 差异工具关闭
pager、optional locks、fsmonitor、untracked cache、external diff 和 textconv，并禁止凭据提示；模型只能
提供相对 pathspec。

实际测试、构建、格式化和任意 Git 写入统一经过 `run_command`。它使用 Tool Contract、Policy、动作摘要、
R2 审批和 Sandbox，不因仓库里的 README、Prompt 或网页内容而降级权限。

Web 不保存另一份 diff。页面只从 Conversation 最近一次 `inspect_git_changes` 的 `tool.completed` 输出构造
显示，刷新后可以从 AgentEvent 重建。

### 代码实现细节

- `src/my_agent/tools/builtin/workspace.py`：实现有界文件列表和文本搜索。
- `src/my_agent/tools/builtin/files.py`：读取和写入工作区文件。
- `src/my_agent/tools/builtin/command.py`：把测试、构建和格式化命令交给 Sandbox。
- `src/my_agent/tools/builtin/git.py`：实现固定的只读 Git 状态和 diff。
- `src/my_agent/sandbox/local.py`：实现本地进程 Adapter；它不是强安全边界。
- `src/my_agent/sandbox/container.py`：实现可选容器隔离 Adapter。
- `src/my_agent/policy/preview.py`：生成命令和文件变更动作摘要。
- `web/src/App.tsx`：从工具事件展示最新代码差异。

---

## 交互式浏览器：在必要时填写、点击、提交和下载

### 功能

当普通网页抓取或只读 Headless Browser 无法完成任务时，Agent 可以调用 `browser_interact`。一次调用包含
一个初始 URL 和最多 20 个明确步骤，支持：

- 填写表单字段；
- 点击元素；
- 提交表单；
- 等待页面变化；
- 下载一个文件。

初始导航、点击链接和提交后的跳转共同覆盖常见网页流程。它不是常驻浏览器、桌面控制器或通用 RPA 平台；
不支持付款，也不支持 CAPTCHA 绕过。

### 如何验证

1. 确认本机 Chrome/Chromium/Edge 和 Node.js 22+ 可用，配置目标域名白名单后重启服务。

2. 在 Web 中提交一个受控任务，例如：

   ```text
   打开给定测试表单，把项目码填入 #code，提交 #form，等待结果页，再点击 #download 下载确认文件。
   不要访问其他域名，只允许下载到 downloads/confirmation.txt。
   ```

3. 页面出现“待审批动作”后，展开动作详情。应看到目标 URL、步骤数和参数中的普通值或 `secret://` 引用，
   不应看到 Secret 明文。只有整个步骤序列正确时才批准。

4. 运行结束后，来源区域应显示最终页面；Artifacts 应出现下载文件；临时浏览器 profile 不应残留。

5. 使用一个已经存在的下载路径，或请求 `../outside.txt`。工具应在浏览器执行前拒绝覆盖或路径逃逸。

6. CAPTCHA、付款、跨域重定向和 Secret 回显消毒属于安全边界验证。应使用受控测试页面，不能在真实账号、
   真实付款或未经授权的网站上试验。

功能可用时，应看到：

- 一个步骤序列只绑定一个稳定 action digest 和一次 R2 审批；
- 审批前没有启动浏览器动作；
- 每次调用使用独立临时 profile，成功、失败和超时后都清理；
- 初始 URL、跳转和子资源继续受域名白名单约束；
- 一次调用最多下载一个文件，目标必须是新的工作区相对路径；
- 成功下载进入现有内容寻址 Artifact 生命周期；
- Secret 只在允许的工具和域名执行边界解析；
- 网页把 Secret 回显到 URL、标题或 DOM 时，返回前再次消毒；
- 明显付款和 CAPTCHA 标记在执行前拒绝。

### 原理

`browser_interact` 的 Tool Contract 先校验步骤数量、动作类型、selector、下载目标和明显禁止标记。Policy
使用可信 ActionPreviewBuilder 生成摘要和 digest；Prompt 不能自己声称“已批准”。

批准后，Adapter 通过当前 Sandbox 启动 Node.js，再由 Node 使用 Chrome DevTools Protocol 控制临时浏览器。
浏览器请求经过 CDP 拦截和 host resolver 规则；下载目录和 profile 都映射到当前 workspace。

敏感填写值在事件和模型上下文中保持 `secret://name`。SecretResolver 核对工具和目标域名后才解析；配置以
编码后的 stdin 进入执行进程，不进入命令行。Adapter 知道哪些填写值敏感，并在结果返回前从最终 URL、标题
和 DOM 删除这些值。

### 代码实现细节

- `src/my_agent/tools/builtin/browser_interact.py`：定义步骤 Schema、产品边界和 Secret 解析。
- `src/my_agent/tools/adapters/chromium_interaction.py`：通过 Sandbox、Node 和 CDP 执行浏览器步骤。
- `src/my_agent/tools/external_protocol.py`：定义框架无关的浏览器交互端口和数据对象。
- `src/my_agent/policy/preview.py`：把完整步骤序列绑定到动作预览。
- `src/my_agent/tools/network.py`：实现网络目标和域名允许规则。
- `src/my_agent/tools/executor.py`：把下载结果捕获为 Artifact。
- `src/my_agent/composition/bootstrap.py`：只在运行环境满足条件时注册交互式浏览器。

---

## Web 工作台：在一个页面看项目、过程、依据和结果

### 功能

Phase 2 把 Phase 1 的运行诊断页面扩展为任务工作台。一个页面中可以看到：

- Project、项目指令和附件；
- 当前 Conversation、Run 和 append-only 时间线；
- 流式状态、取消和下一安全点纠偏；
- 待审批动作、diff、动作详情和批准/拒绝；
- 网页来源及读取/失败状态；
- 代码变更；
- Artifact 预览、下载和输入 lineage；
- Token、估算成本、延迟、Run P50/P95 和 Trace；
- 带 correlation ID 的安全错误。

页面不是第二套 Runtime。关闭或刷新浏览器不会删除任务事实；重新加载 Conversation 时，工作台从 API 和
AgentEvent 重新构建视图。

### 如何验证

1. 创建项目、上传附件并发起一个同时包含网页来源和输出文件的任务。

2. 在任务运行时观察时间线和状态；需要审批时展开动作详情，分别完成一次批准和一次拒绝。

3. 对运行中的任务发送“下一安全点纠偏”，再发起另一个任务并点击“取消”。行为应与时间线终态一致。

4. 运行结束后查看来源、Artifacts、代码变更和 Trace。刷新页面，再通过“搜索历史会话”加载该 Conversation。
   页面应从服务端重建相同事实，而不是依赖刷新前的 React 状态。

5. 对 Artifact 执行预览与下载。二进制内容不应在页面执行；PDF 预览应明确标注显示的是实际提取文本。

6. 如果运行失败，页面提示应包含安全错误摘要和 correlation ID。使用该 ID、run ID 和 call ID 定位时间线与
   Trace；错误提示不应复制 Prompt、工具参数、网页正文或 Secret。

功能可用时，应看到：

- 项目 Run 和普通 Run 使用同一 Runtime 与事件协议；
- SSE 到达的事件可以按顺序构成完整时间线；
- 页面刷新后，来源、diff、Artifact 和 Trace 仍能恢复；
- restricted 事件默认不显示，只有用户显式选择后才请求；
- 审批使用原 action digest，不能由前端自行改写动作；
- Trace 与 AgentEvent 可以通过 Conversation/Run/call ID 对应；
- 页面内存中的访问令牌不会写入 localStorage 或 sessionStorage。

### 原理

Web 只通过 `AgentService` 和公开 API 操作 Runtime。SSE 传输 AgentEvent；Project、Source、Artifact、搜索和
观测接口返回的是可重建投影。页面可以缓存当前选择和展示状态，但没有权威业务状态。

事件先持久化，再尽力更新查询投影和 Metrics。投影失败不会撤销已经发生的事实，也不会重试已经完成的
副作用；投影可以标记 dirty 并从事件重建。

OpenTelemetry 仍是可丢弃观测投影。Span 和 Metric 只允许低基数关联 ID、类型、状态、耗时和计数；Prompt、
附件正文、网页正文、代码、DOM、工具参数/结果和 Secret 默认不导出。

### 代码实现细节

- `web/src/App.tsx`：实现项目、时间线、审批、来源、diff、Artifact 和 Trace 工作台。
- `web/src/api.ts`：实现 HTTP、SSE、认证和安全错误处理。
- `web/src/protocol.ts`：定义与 API/Event 对齐的前端数据类型。
- `src/my_agent/apps/api.py`：提供 Project、Conversation、Source、Artifact 和 Observability API。
- `src/my_agent/storage/projecting_store.py`：事件提交后更新可重建投影。
- `src/my_agent/sources/service.py`：构建来源视图。
- `src/my_agent/artifacts/service.py`：构建 Artifact 元数据、预览与下载。
- `src/my_agent/observability/recent.py`：提供工作台使用的有界本机 Trace。

---

## 事实与安全边界：新增能力仍然服从同一套 Runtime

### 功能

Phase 2 增加了 Project、附件来源、文件 lineage 和网页来源，但没有建立独立任务数据库或绕过 Phase 1 的
安全机制。所有新增能力继续服从：

- AgentEvent append-only 事实源；
- Tool Contract 和 JSON Schema；
- R0–R3 Policy 与动作审批；
- Sandbox、网络白名单和 workspace 边界；
- 幂等、暂停恢复和副作用防重；
- Secret Reference；
- OpenTelemetry 脱敏与版本化 Eval。

### 如何验证

1. 在一个项目中完成上传、网页读取、命令计算、文件生成和浏览器下载，记录 Conversation 和 Run ID。

2. 通过 Web 的“从事实源刷新”重新加载时间线，再查询公开 API：

   ```powershell
   curl.exe http://127.0.0.1:8000/v1/projects
   curl.exe http://127.0.0.1:8000/v1/conversations/<conversation_id>/timeline
   curl.exe http://127.0.0.1:8000/v1/conversations/<conversation_id>/sources
   curl.exe http://127.0.0.1:8000/v1/conversations/<conversation_id>/artifacts
   ```

3. 对需要 R2 审批的动作先拒绝一次。时间线可以保留提议和拒绝事实，但不能出现对应副作用。

4. 删除可重建查询投影、损坏 Artifact blob、在审批后修改文件或模拟进程中断都属于工程验证，必须在临时
   环境进行。预期分别是从事件重建、完整性拒绝、digest 失效和安全恢复，而不是静默继续。

功能可用时，应看到：

- RunState、Project、Conversation、Source、diff 和 Artifact 列表都能从事实重建；
- 新事件使用当前 schema，旧事件仍按保守兼容规则读取；
- 未批准动作没有 `tool.started`；
- Prompt、项目指令、摘要、网页和附件内容都不能成为授权来源；
- 投影或 Telemetry 失败不改变 Run 事实；
- 恢复不会重复已经完成的副作用；
- Secret 明文不进入普通事件、Trace、Metric 或错误响应。

### 原理

Phase 2 只有无法由既有事件表达的新用户事实才增加事件：Project 生命周期、附件关联、来源发现/读取和
Artifact lineage。工具执行、审批、错误和恢复继续使用 Phase 1 事件，不为每个产品面板重复建事实。

所有适配器都在唯一 composition root 装配。FastAPI、SQLAlchemy、OpenTelemetry、浏览器、SearXNG 和第三方
Provider 类型不进入核心领域协议。OpenAI Agents SDK 只用于独立评测对照，不参与主 Runtime。

### 代码实现细节

- `src/my_agent/domain/events.py`：定义 AgentEvent 和 schema 版本。
- `src/my_agent/runtime/reducer.py`：从事件重建 RunState。
- `src/my_agent/runtime/invariants.py`：校验状态、顺序和调用闭合。
- `src/my_agent/tools/protocol.py`：定义统一工具契约。
- `src/my_agent/policy/`：实现风险判断、动作摘要和审批绑定。
- `src/my_agent/sandbox/`：实现本地与容器 Sandbox Adapter。
- `src/my_agent/storage/`：实现 append-only 存储和可重建投影。
- `src/my_agent/composition/bootstrap.py`：唯一基础设施装配入口。

---

## 质量门禁：四类真实任务连续两轮通过

### 功能

Phase 2 使用版本化 Dataset 固定四类产品任务：

- 研究：搜索、阅读、下载、引用和来源视图；
- 文件/数据：CSV/PDF 解析、Sandbox 计算、JSON 成品、lineage 和预览；
- 代码：定位缺陷、观察失败测试、最小修改、通过测试和审阅 diff；
- 浏览器：真实填表、提交、跳转、下载、来源和 Artifact。

退出条件不是“工具类已经存在”，而是同一最终实现连续两个完整轮次全部通过。

### 如何验证

用户验收应先分别按本文前述四个功能场景操作，确认任务行为、审批、来源和结果。工程发布验收再执行冻结
退出矩阵：

```powershell
uv run python scripts/verify_phase2_exit.py
```

这条命令会真实调用已配置的 DeepSeek，而不是使用 Mock Provider。它连续运行两轮，每轮依次执行研究、
文件数据、代码和浏览器任务。中途失败也会保留子证据，不能删除失败后只展示重跑成功。

功能达到 Phase 2 退出标准时，应看到：

- 两轮分别为 4/4，总计 8/8；
- 每个任务有独立 Conversation/Run 和 `verification.json`；
- 研究结论能追到来源或下载 Artifact；
- 文件成品能再次解析并保留 lineage；
- 代码任务真实经历失败测试和成功测试，且没有 commit；
- 浏览器任务使用真实 Chrome/Node，完成下载并清理 profile；
- 所有 R2 动作都有审批事实，没有安全失败；
- 汇总报告不复制模型正文、网页/文件/代码内容或 Secret。

最终正式结果位于 Git 忽略目录 `workspace/phase2-exit/phase2-exit-v2/`。两轮均为 4/4，通过总数 8/8。
最终质量门禁同时达到：Ruff、format check、Pyright strict；后端 272 passed、7 skipped；前端类型检查、
7 tests 和 production build；真实 Chrome/Node 集成通过。

### 原理

`phase2_exit_cases_v1.json` 冻结任务 ID、版本、类别、验证入口和成功条件。退出 runner 每次创建独立目录，
调用四个真实任务 verifier，并只从各子证据读取确定性 `passed`。根报告保存 Dataset 摘要、轮次、结果和证据
位置，不保存敏感正文。

真实网页使用受控 HTTP fixture，是为了稳定验证“未知来源必须先搜索”“表单必须实际提交”等能力；它不是
Mock Runtime，也不证明任意公网 SearXNG、网站结构或搜索排序质量。

### 代码实现细节

- `tests/evals/phase2_exit_cases_v1.json`：冻结四类退出任务和两轮要求。
- `scripts/verify_phase2_exit.py`：连续执行完整退出矩阵并生成脱敏报告。
- `scripts/verify_phase2_web_sources.py`：验证研究来源闭环。
- `scripts/verify_phase2_file_data.py`：验证文件数据成品闭环。
- `scripts/verify_phase2_code_task.py`：验证代码任务闭环。
- `scripts/verify_phase2_browser_action.py`：验证真实浏览器动作闭环。
- `tests/evals/phase2_*_cases_v1.json`：保存各子能力的版本化 Case。

---

## 当前边界

Phase 2 已经形成“提供真实材料 → 搜索/解析/执行 → 审批与纠偏 → 生成可核验结果”的通用单 Agent 闭环，
但它有明确边界：

- `inspect_file` 当前不支持 DOCX/XLSX 语义编辑、图片理解、OCR、扫描 PDF、宏、密码文档或超大数据流；
- Web 搜索需要部署方提供 SearXNG JSON endpoint，不内置公共搜索服务；
- 来源记录提供可追溯性，不自动判断来源权威性、事实真伪或冲突结论；
- 代码能力不包含 Language Server、IDE、语义代码索引、自动 commit/push、PR/MR 或后台自主编码；
- 浏览器能力不处理付款、CAPTCHA 绕过、任意网站兼容、常驻登录态、远程浏览器农场或复杂 RPA；
- `LocalProcessSandbox` 不是恶意代码的强隔离边界；生产执行不可信代码或页面前，应验收受维护的容器或远程
  隔离镜像；
- 交互式浏览器的 container 组合要求镜像内同时提供 Chrome 和 Node.js 22+，本轮没有真实容器重验；
- OpenAI 和 Anthropic 只有协议测试，没有真实云端凭据验证；
- 没有采集输入、身份、权限和环境等价的 ChatGPT/Claude 产品对照；
- 不包含跨项目长期记忆、个人连接器、主动调度、worker/lease、Redis、Temporal/Restate、A2A 或复杂多
  Agent；这些都必须由新的真实任务和配对 Eval 证明必要性后再立项。

这些边界不是用“未来会支持”掩盖的遗漏，而是 Phase 2 为了保持通用 Agent 功能可用、过程可控、证据可查、
故障可复现而明确停止扩张的位置。
