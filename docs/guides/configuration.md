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
| `MY_AGENT_PROVIDER` | `demo` | `demo`、`openai`、`deepseek`、`volcengine`、`anthropic` 或 `compatible` |
| `MY_AGENT_MODEL` | 按 Provider 决定 | 可选的模型覆盖值 |
| `MY_AGENT_DEEPSEEK_API_KEY` | 空 | DeepSeek 密钥。JSON 字段为 `deepseek_api_key` |
| `MY_AGENT_VOLCENGINE_API_KEY` | 空 | 火山方舟 Agent Plan 专属密钥。JSON 字段为 `volcengine_api_key`；不同于按量付费方舟密钥 |
| `MY_AGENT_ANTHROPIC_API_KEY` | 空 | Anthropic 密钥。JSON 字段为 `anthropic_api_key` |
| `MY_AGENT_COMPATIBLE_BASE_URL` | 空 | `compatible` 的 OpenAI Chat Completions `/v1` 基地址；必须是无内嵌凭据的绝对 HTTP(S) URL |
| `MY_AGENT_COMPATIBLE_API_KEY` | 空 | compatible endpoint 可选密钥；无鉴权的本地服务可留空 |
| `MY_AGENT_DATABASE_URL` | `~/.my-agent/events.db` | SQLAlchemy 异步数据库 URL。默认和历史值 `sqlite+aiosqlite:///./my-agent.db` 都指向系统会话库；PostgreSQL 等显式 URL 保持不变。TUI 与 `serve` 共用 |
| `MY_AGENT_WORKSPACE` | 当前目录 | 当次启动的工具根目录。不写入 `settings.json` |
| `MY_AGENT_SANDBOX_BACKEND` | `local` | `local`、`container` 或 Windows 上的可选 `wsl_bubblewrap`；后两者需对应隔离运行时 |
| `MY_AGENT_SANDBOX_CONTAINER_IMAGE` | `python:3.13-alpine` | container backend 使用的固定镜像 |
| `MY_AGENT_SANDBOX_CONTAINER_RUNTIME` | `docker` | Docker-compatible CLI 名称或绝对路径 |
| `MY_AGENT_SANDBOX_WSL_DISTRIBUTION` | `Ubuntu` | Bubblewrap backend 使用的 WSL 发行版；发行版内须有 `bwrap`、`prlimit`、`python3` |
| `MY_AGENT_SANDBOX_WSL_PYTHON_ENVIRONMENT` | 空 | 可选的 WSL 绝对路径；作为只读 Python 虚拟环境挂载进沙箱，不允许模型在运行中安装包 |
| `MY_AGENT_ALLOW_PRIVATE_NETWORK_TOOLS` | `false` | 是否允许 Web/浏览器访问回环或私网；启用代表部署方显式接受风险 |
| `MY_AGENT_NETWORK_ALLOWED_DOMAINS` | `[]` | Web/浏览器域名 JSON 白名单；支持精确域名与显式 `*.example.com`，空列表拒绝全部目标 |
| `MY_AGENT_WEB_SEARCH_BACKEND` | 空 | 推荐 `exa`，兼容 `searxng`、`ddgs_bing`；显式配置优先，否则 SearXNG endpoint 优先于 Exa key |
| `MY_AGENT_EXA_API_KEY` / `EXA_API_KEY` | 空 | Exa Search API 密钥（JSON 字段 `exa_api_key`）；两者同时存在时前者优先。有密钥且未选其他后端时自动启用 Exa |
| `MY_AGENT_WEB_SEARCH_ENDPOINT` | 空 | 可选 SearXNG JSON Search API 绝对 URL；配置后注册 `web_search`，endpoint 域名仍须进入网络白名单 |
| `MY_AGENT_BROWSER_EXECUTABLE` | 自动发现 | Chrome/Chromium/Edge 可执行文件；container 模式需显式配置镜像内路径 |
| `MY_AGENT_BROWSER_AUTOMATION_RUNTIME` | 本地自动发现 `node` | 交互式浏览器使用的 Node.js 22+ 可执行文件；container 模式必须显式配置镜像内路径 |
| `MY_AGENT_MCP_SERVERS` | `[]` | JSON 数组；预先配置 MCP server 名、executable、arguments、cwd、timeout 和协议版本 |
| `MY_AGENT_SECRET_DEFINITIONS` | `[]` | Secret reference JSON；每项含名称、SecretStr 值、允许工具和可选允许域名，明文不得进入 Prompt/事件 |
| `MY_AGENT_MAX_TURNS` | `12` | 一次 run 最多模型轮数，可配置 1～200；GAIA 评测脚本默认 200 轮 |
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

四层指令之后，运行时追加动态日期上下文：`Current date` 与 `Timezone`（时区名称及 UTC 偏移），
来源标为 `runtime`、版本 `runtime-date-v1`。日期取自运行进程的本机时区，不在基础提示词中写死。
每次新 Run 或 Follow-up 重新生成；同一 Run 内、暂停恢复及 Retry 保留开始时快照，文案明确其为
运行开始时的日期锚点。跨日后的新用户请求会刷新；长时间暂停后的旧 Run 不代表实时日期已刷新。
同一天同一时区不加入秒级时间，避免每次装配都改变内容哈希。日期上下文不替代任务指定的历史日期，
也不能自动证明查询已覆盖完整时间范围。

新 Run 开始时读取文件并固定快照。同一 Run 暂停后恢复、Retry 都沿用该快照；会话的下一次 Follow-up 是新 Run，会重新读取文件。指令计入输入 Token 预算，不能依赖摘要压缩腾出空间。`AGENTS.md` 只提供任务指导，不能授权工具、扩大工作区或绕过审批；实际权限仍由运行时策略决定。

目前不支持用系统路径中的文件完全替换基础指令，也不扫描父级目录的多层 `AGENTS.md`。

基础指令同时包含通用的范围与分页查询规则：查询前简要明确总体范围、匹配口径和停止条件；
查询后核对实际范围、排序、截断及续页。当前窗口无命中或到末尾，不代表整个任务已经查完。
“最早”需要核验完整前缀，计数及全局比较需要完整相关集合；证据充分可以提前停止。
数据无法继续读取或预算耗尽时，应说明缺失范围与未完成状态，不能把下一步计划当成完成答案。
这些是模型行为指引，复用现有读取、搜索和分页工具，不增加后台自动翻页，也不是确定性覆盖保证。

外部记录分页通常每页请求 500 条，系统提示词要求单页不超过 2000 条，并遵守来源更小的上限。
这不是通用 URL 参数的代码硬校验，也不适用于 PDF 页数、文件行数或搜索命中数。
即使 500 条也可能过大，模型应按工具错误继续缩小单页或查询范围，同时完成所需范围的逐页覆盖。
源响应被截断会明确报错；完整保存后仅展示不完则使用同一 `ref`/`next_cursor` 续读，
不能混为一谈。未知异常只给出安全检查路径，不猜测原因或放宽权限。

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

Windows 上若 Docker daemon 不可用，可选择 `wsl_bubblewrap`。它通过 WSL 中的 Bubblewrap 创建独立
挂载/网络/PID 命名空间，只映射本次 workspace 和 Linux 系统只读目录，清空宿主环境变量，并用
`prlimit` 与超时约束 CPU、地址空间及文件大小。可另挂载预先安装的 Python 虚拟环境，但只能只读；
这是可选的本机评测隔离环境，不等同于具备完整磁盘配额和生产级加固的容器。首次使用前必须实际运行
隔离预检；不能因配置了 WSL 就自动批准本地命令。
用于本次评测的计算依赖版本保存在 `scripts/wsl-sandbox-requirements.txt`；在 WSL 中用
`uv venv --python /usr/bin/python3 /path/to/sandbox-venv` 创建独立环境，再以
`uv pip install --python /path/to/sandbox-venv/bin/python -r /mnt/d/my-agent/scripts/wsl-sandbox-requirements.txt`
安装。实际项目路径可通过 `wslpath` 转换；评测参数只接收已存在环境的绝对 Linux 路径。
其中 `pypdf` 支持在隔离命令中按页/版式处理 PDF。依赖须在评测之间安装，不能在运行中改变环境。
评测清单记录实际沙箱中的 Python/包版本和依赖规格哈希，不能用宿主安装版本代替。
`scripts/verify_sandbox_pdf.py` 可用无关两页夹具同时核验 PDF 读取、只读挂载和断网隔离。

`workspace/` 与源码目录分离。文件工具和命令工具不能通过 `..` 访问该目录之外的内容；目录中的
运行产物默认被 Git 忽略。

Web 与浏览器只接受 HTTP(S)，目标和每次 redirect 都必须命中 `MY_AGENT_NETWORK_ALLOWED_DOMAINS`，并且
默认拒绝私网地址；两者每次调用均为 R2 审批。浏览器同时用 host resolver 规则阻止页面 redirect 和
子资源访问白名单外域名。MCP server 不能由模型动态指定，只能从 `MY_AGENT_MCP_SERVERS` 选择；默认协议
版本为 `2026-07-28`，旧 server 可显式配置例如 `2025-11-25`。

Web 搜索推荐使用 Exa Search API。将 API key 写入用户级 `settings.json`，并把 `api.exa.ai` 加入
网络白名单；也可只设置环境变量 `EXA_API_KEY`（或 `MY_AGENT_EXA_API_KEY`）。有密钥且未显式选其他后端时会自动注册
`web_search`。搜索每次仍需 R2 审批。Exa 不支持本工具通用的 `language` 参数，因此该参数对 Exa
不生效，查询内容会原样发送。搜索结果只包含标题、URL 和有限长度的 highlights 摘要；读取目标
网页仍由 `web_fetch` 完成，目标域名须另外获准。例如：

```json
{
  "exa_api_key": "你的 Exa API 密钥",
  "network_allowed_domains": ["api.exa.ai"]
}
```

如需后续读取任意公开搜索结果，可按风险接受程度将目标域名另行加入白名单；`"*"` 表示放行
公网域名但仍拒绝非公网 IP。Exa key 仅作为请求头发送到固定的 `https://api.exa.ai/search`，
不会进入模型上下文、搜索结果或 GAIA manifest。Exa API 可能计费，请留意账号额度。

已有 SearXNG JSON Search API 仍可使用；对应实例必须启用 JSON format。未设置后端但配置 endpoint
时仍自动选用 SearXNG，以兼容旧配置。例如：

```dotenv
MY_AGENT_WEB_SEARCH_ENDPOINT=https://search.example.com/search
MY_AGENT_NETWORK_ALLOWED_DOMAINS=["search.example.com","docs.example.com"]
```

旧的 `ddgs_bing` 仍可显式使用，但它通过公开搜索页面获取结果，可能超时或被限流，
不再是推荐后端，也不是微软官方 Bing Search API；需要放行 `www.bing.com`。

搜索结果中的任意 URL 只是外部不可信数据，不会自动获得访问权；只有目标域名已在白名单且用户批准后，
`web_fetch`、`browser_render` 或 `web_download` 才能实际读取。`web_download` 还要求相对工作区路径，超限
响应不会写入部分文件，成功文件会进入现有内容寻址 Artifact 生命周期。

下载默认预算仍为 10 MB；模型可在动作参数中显式申请最高 50 MB，整体执行限时 125 秒，
仍须原有审批、域名和工作区路径检查。文件字节不会直接进入模型上下文。
`exa_contents` 将实际收到的整份抽取结果交给执行器保存，不再进行 100,000 字符切段，
也不再提供 `offset_chars`。过长结果只在展示给模型时分页；使用同一 `ref` 的
`tool_result_read(cursor=next_cursor)` / `tool_result_search` 继续读取，不重复请求 Exa。
全文请求使用 `text: true`，不再主动指定字符上限；单次解码后响应采用 64 MiB 的传输/内存异常兜底，
超限明确报错，不将部分响应当成成功结果。这不是模型上下文预算。
Exa 自身仍可能限制抽取量；真实请求中主动指定超过 1,000,000 字符被业务校验拒绝，
不能通过移除请求字段声称绕过了服务限制。`extraction_limit_characters=null` 表示未指定本地字符上限，
`extraction_may_be_truncated=true` 表示来源仍可能被抽取服务省略，不表示本地截断。
`total_characters` 是收到的抽取文本长度，`source_coverage=unverified` 表示来源完整性未验证；
即使未达到请求上限，也不能保证 Exa 没有省略内容。上下文交付信封使用
`delivery_status=partial`、`delivery_truncated`、`has_more`、`next_cursor` 表示本地展示范围，
与来源 `source_truncated` 分开；旧记录的外层 `truncated` 仍按旧格式恢复。
不能据此推断网站/API 自身是否分页；本地读完也不代表完整原文读完。
长搜索结果的预览会在同一正文预算内保留来源标题/完整 URL 目录；被省略的目录项有明确计数，
原始结果仍可通过结果读取/搜索工具恢复，搜索目录不等同于已读取来源正文。

### 交互式浏览器

配置 Chrome/Chromium/Edge 后始终提供只读 `browser_render`。同时发现 Node.js 22+ 时，本地模式还会注册
`browser_interact`；container 模式不会猜测镜像内容，必须同时显式配置镜像内的浏览器路径和
`MY_AGENT_BROWSER_AUTOMATION_RUNTIME`。一次调用最多执行 20 个明确步骤，可填写、点击、提交、等待和下载
一个文件；整个步骤序列绑定到一次 R2 动作预览和审批。浏览器使用每次调用独立的临时 profile，结束后删除。

视频 `seek.time_seconds=30` 表示精确的 `30.000` 秒。工具保持暂停定位，并核验覆盖该时刻的
帧区间 `[frame_time_seconds, frame_end_seconds)`，不再接受固定 ±0.25 秒的近似帧。
浏览器时间戳存在微小数值舍入，但帧区间归属必须通过半开区间检查；帧起点早于目标不代表取错帧。
区间验证通过时返回 `verification="frame_interval"`；组合 screenshot 成功后还返回
`screenshot_verified=true`，截图前后均检查播放器、来源与已观察帧的一致性。
缺少视频帧回调、无法在有界探测内取得帧边界或捕获期间发生变化，明确返回媒体错误，
不静默退化为附近帧。播放器显示 `0:30` 不能替代精确时间，可能实际已到 `30.x` 秒。

初始 URL、跳转和子资源继续受域名白名单约束；下载只能写入不存在的工作区相对路径，成功后进入 Artifact。
凭据用 `secret://name` 传入，只在已允许工具和域名的最终执行边界解析，返回的 URL、标题与 DOM 还会再次
消除秘密回显。付款与 CAPTCHA 操作不在支持范围；当前拒绝明显相关的 URL、选择器和下载目标，但这不是对
任意网站业务语义的完美分类器，用户仍须核对动作预览。

### 文件解析与成品

`inspect_file` 支持 UTF-8 文本、Markdown、JSON、CSV、带文本层的 PDF，以及 DOCX、XLSX、PPTX。
PDF 可按页码使用 `start`/`limit` 分页（每次最多 20 页）；Office 文件也可用 `start`/`limit` 分页，
XLSX 可用 `section` 选择工作表；如果单页内容超出 `max_chars`，
通过返回的 `next_char_offset` 继续读取，不会跳过被截断的文字。损坏的文件、加密 PDF 或不支持的扩展名
会明确报错。单个源文件上限 10 MiB，正文默认 20,000、最大 40,000 字符。
`search_workspace_text` 可指定单个 PDF 按页查关键词（每次最多扫描 100 页，`next_cursor` 续扫），
也可指定单个 UTF-8 文件；目录检索仍只覆盖 UTF-8 文件。
目前 Office 解析的是文档文字、表格和幻灯片文字，不会自动识别嵌入图片或扫描 PDF。

在 `deepseek-v4.1-flash`（火山引擎）下，`view_image` 可读取工作区内 PNG、JPEG、WebP 图片（至多
10 MiB、2500 万像素），把图片作为下一次模型输入；事件库只保留文件路径、哈希和尺寸，不保存 Base64。
文件改变后需重新调用。它不生成图片，也不处理用户直接上传图片的入口。
模型请求只携带最近 3 次成功图片工具结果的像素；更旧的结果按时间替换为路径/页码/区域提示，
需要时可再次打开。事件库里的原始记录和图片文件不因此删除。

安装可选依赖 `uv sync --extra vision-ocr` 后，会注册本地 `read_image_text`：对工作区图片按原图坐标
截取、识别并分页返回逐行文字、置信度和位置。OCR 对密集截图的重复文字有帮助，但分数上下排版等
可能被误读，精确题目仍应和 `view_image` 像素核对。

安装可选依赖 `uv sync --extra vision-pdf` 后，视觉模型还会获得 `view_pdf_page`：将工作区内
至多 64 MiB 的 PDF 指定页渲染为受限 PNG，显示实际版式、图表或扫描内容。可显式设置
`dpi`（72—240，默认 120）和 `rotate_degrees`（0/90/180/270，默认 0）读取密集或侧向页面。
渲染图写在同一工作区，事件库只记录图像引用与哈希，不保存像素；每页渲染上限 2500 万像素、图片 10 MiB。

`transcribe_audio` 是独立的 MP3/WAV/M4A 转写工具，使用火山引擎订阅中的
`doubao-seed-2.0-mini`，不要求主模型支持音频。它会将工作区音频发送到外部服务，属于 R2，常规运行
仍需审批。单文件上限 10 MiB。GAIA 评测器可用 `--approve-attachment-audio` 只审批本题复制的音频附件；
`--approve-sandboxed-commands` 仅在 Docker 容器或已通过隔离预检的 WSL Bubblewrap 中可用，
不会在本地进程模式下跳过通用命令审批。WSL 可通过
`--sandbox-wsl-python-environment` 指定预先安装的只读计算依赖。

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
基于遍历位置的游标可能失效，应重新检索。大型工具结果只保存一次原文，首次返回连续的有界内容、
`result_ref` 和 `next_cursor`；不能为了补读输出重新执行原始动作。预算连首段元数据都放不下时，
首次只返回精简恢复指引，再用下面的工具读取。

- `tool_result_read` 默认 `start_line=1, limit=100`，最多请求 2000 行；实际输出同时受最终序列化
  字节预算与 10000 个估算 token 限制（包含元数据、工具消息开销和 JSON 转义），不保证一次返回全部请求行。
  继续读取时传同一个 `ref` 和返回的 `next_cursor`，不要自行计算偏移。单行超长时按完整 Unicode 字符分片，
  `partial_start_line` / `partial_end_line` 标明行是否完整；游标接着读该行，不跳过剩余内容。
- JSON 容器使用带字段路径的 `readable-text-v1` 视图，正文换行恢复为真实换行；原始 JSON 字节另行保留不变。
  行号、搜索位置属于这个视图，不是原始 JSON 的行号；结构失真警告会在后续页和搜索中保留，必要时由模型主动看图核验。
- `tool_result_search` 做字面关键词搜索，默认忽略 ASCII 大小写，扫描窗口默认 1048576 个字符
  （参数上限 4194304），边界额外检查至多“关键词长度减一”个字符，避免跨界漏匹配；不是 token 或字节。
  用同一个 `ref/query` 和 `next_cursor` 继续，不能把未扫描范围当作不存在。
  `max_matches` 控制命中数，也接受别名 `max_results`；`context_chars` 是每侧上下文的最大值，密集命中时会缩小，
  需要更宽范围可请求一个命中或把其 `read_cursor` 传给读取工具。
- `has_more=false` 只表示当前位置到达末尾，不代表前面所有范围已读或事实已核验。分页、搜索返回值不会再次保存成新的长结果。
- 兼容旧的显式 `offset_bytes/limit_bytes/tail_bytes` 读取以及 `offset_bytes/max_scan_bytes` 搜索；
  原文字节偏移只用于这条兼容路径，以 `next_offset_bytes` 继续。若切开 UTF-8 字符，`content_base64` 保留精确原始字节。
  不要把字节参数和行号、字符扫描或游标参数混用。

目前首次读取需要构建完整可读视图；每个读取/搜索工具实例缓存最多 8 个视图、合计 200 万字符，超大视图不缓存。
这不是面向任意大结果的流式索引实现；原文保存仍受存储配额约束。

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

项目内置 `https://api.deepseek.com` 和 `deepseek-flash`（DeepSeek-V4.1-Flash），只需提供密钥：

```dotenv
MY_AGENT_PROVIDER=deepseek
MY_AGENT_DEEPSEEK_API_KEY=你的密钥
```

如显式配置 `MY_AGENT_MODEL=deepseek-v4.1-flash`，Provider 会在请求边界将其映射为官方
API 模型名 `deepseek-flash`。该模型使用 1M 上下文窗口，最大输出 384K。

API Key 不得写入 Python、测试、README 或提交到 Git。写在用户目录的 `settings.json` 或进程环境变量中；生产环境应使用
系统环境变量或密钥管理服务。

## 火山方舟 Agent Plan

内置 Agent Plan 的 OpenAI Responses 兼容地址 `https://ark.cn-beijing.volces.com/api/plan/v3`，默认模型 `deepseek-v4.1-flash`。订阅密钥只从 `MY_AGENT_VOLCENGINE_API_KEY` 环境变量或用户配置读取，不能使用普通方舟按量付费密钥。不要把真实密钥写入工程 `.env`、源码或提交记录。

本 Provider 使用火山官方 `arkruntime` SDK 调用 Agent Plan 的 Responses API，支持真实文本流式输出和工具调用。切换 SDK 是局部的：其他 Provider 继续使用原有客户端。Agent Plan 工具流的首个 `arguments` 可能是 `null`，最终完成事件才提供完整参数；本 Provider 不自行执行不完整的参数增量。

```powershell
$env:MY_AGENT_PROVIDER = 'volcengine'
# 先在操作系统环境或密钥管理器中设置 MY_AGENT_VOLCENGINE_API_KEY。
uv run my-agent run '请简短回答：2 + 2 等于几？'
```

切换同一订阅支持的其他模型时设置 `MY_AGENT_MODEL`；已登记模型的上下文、输出上限与超时随模型自动切换。当前参数表包含 `deepseek-v4.1-flash`、`deepseek-v4-flash`、`deepseek-v4-pro`、`ark-code-latest`、`doubao-seed-2.1-lite`、`doubao-seed-2.1-pro` 和 `kimi-k3`；未登记模型名称可以调用，但只使用通用保守预算，须先核对官方限制后再登记。官方参考：[Agent Plan OpenAI 接入地址](https://docs.volcengine.com/docs/ark/agent-plan-enterprise-other-tools?lang=zh)、[模型配置示例](https://docs.volcengine.com/docs/ark/agent-plan-enterprise-opencode?lang=zh)。

`kimi-k3` 的独立模型属性为：1,024,000 token 上下文、131,072 token 最大及默认输出、
32,768 token 摘要预留，支持图片输入。当次启动指定 `--provider volcengine --model kimi-k3`
即可选用，不改变默认 `deepseek-v4.1-flash`。订阅端点仍为 `/api/plan/v3`，不是按量付费端点。
工具枚举字段显式声明字符串类型，以兼容模型端的参数校验；本地输入校验及审批不变。

## 格式化文档的图文读取

已登记为支持图片输入的 DeepSeek / 火山模型，在安装 `vision-pdf` 可选依赖后会获得
`read_document` 工具。先用 `inspect_file` / `search_workspace_text` 做文字初筛；PDF/Office
文字提取结果附带结构失真提示，不附带图片，转存长结果时也保留提示。普通文本不加此提示。
由模型主动选择 `read_document` / `view_pdf_page` 看相关页，或用 `view_image` 看局部；
运行时不强制看图，也不因裁剪次数强制调用独立视觉工具。
`read_document` 是显式看图操作，返回所选页图片及辅助布局文字，不是默认文字读取入口。
`start` / `limit` 选择物理 PDF 页，每次最多 3 页，默认 1 页；Office 使用转换后的 PDF 页，
不是 Word 段落、Excel 行号或必然等同于幻灯片编号。长文档先用文字搜索定位，再分页读取，
跨页表格先明确完整候选范围，再按需核验表头、行列、日期、单位和脚注。
文字与源页图片冲突时以源页图片为准；文字提取成功不等于结构已核验。

PDF 直接渲染。DOCX、XLSX、PPTX，以及 DOC/XLS/PPT、ODT/ODS/ODP，使用断网的
`container` 或 `wsl_bubblewrap` 沙箱内的 LibreOffice 转为 PDF，再渲染；沙箱镜像/发行版
须安装 LibreOffice 对应组件和字体。每次转换使用独立 profile、禁用宏，不使用用户桌面
Office，也不在 `local` backend 中自动执行转换。缺失渲染器、转换失败或超时会明确报错，
诊断保存在该次 `document-read-*` 目录的 `render-diagnostics.json`，不悄悄退回纯文本。
中文文档还需安装 CJK 字体；WSL 的 LibreOffice 地址空间预算为 1 GiB，普通命令仍为
512 MiB。容器镜像与其内存配额需单独配置并在目标环境验收，本轮实测使用 WSL。

Office 的字体、分页可能与原作者的 Office 环境不同，输出会注明转换分页的来源；页数或
版式本身就是题目条件时，需核对原版 PDF/页面图片，不能声称转换结果与原版逐页完全相同。

页面引用经过哈希校验后才在 Provider 边界转换为真正的图片输入。大文本结果转存后仍保留
图片引用；请求最多保留最近 3 张页面/图片，旧图仍留在工作区，需要时重新读取。图片不可用
会明确提示视觉核验不完整。代码核对文件/图片指纹及交付状态；表格计数、合计等任务相关
校验仍需 Agent 执行，工具不会自动完成，也不能保证模型正确理解每个单元格。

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
## 运行结束与异常上限

正常情况下由 Agent 自主决定何时给出最终答案。默认允许最多 200 轮模型决策、
300 分钟（18000 秒）运行时间；二者是异常保护上限，不是要求任务必须用满的额度。
可通过 `MY_AGENT_MAX_TURNS`、`MY_AGENT_MAX_WALL_TIME_SECONDS` 覆盖。

`MY_AGENT_TERMINAL_SYNTHESIS_ENABLED` 默认 `false`：不会提前预留收尾窗口、撤掉工具、
降低推理强度或要求立即回答，最后一轮也能正常使用工具。触及硬上限时记录
`run.budget_exhausted`，状态为 `failed`（未完成），不会伪装成成功；现场事件与工具产物保留。
已启动的工具按既有安全边界结束，不会为抢出答案绕过审批或工具超时。

单次模型请求超时不等于整个任务到时。在错误可重试、尚未输出用户可见文字且仍有运行
预算时，循环层最多重试一次正常请求，不撤掉工具；仍失败则记录错误，不无限重试。
单次请求超时设置与任务总时限保持独立。

旧的强制收尾模式仅供显式兼容使用（设为 `true`），不是默认执行路径。
该属性与其他预算随 `RunBudget` 持久化，恢复已有运行时以保存的预算为准。
修改环境变量不会追溯改写既有运行；已耗尽的运行不能直接恢复，可追加消息创建新运行。
