# Web 网络访问与拒绝反馈修复（2026-10-18）

## 问题现象

实际调用 `web_fetch` 读取 `https://pietromurano.org/publications.html` 时失败，界面只有：

```text
Permission was denied. Check the configured workspace and authorization;
use an authorized target or report the blocker. Do not weaken access controls.
[PermissionError]
```

## 原因与复现现场

本机没有 `~/.my-agent/settings.json`。有效配置来自 Windows 用户环境变量：

```text
MY_AGENT_NETWORK_ALLOWED_DOMAINS=["api.exa.ai"]
allow_private_network_tools=false（默认值）
```

用有效配置构造 `HttpxWebClient`，直接读取同一 URL，复现原始异常：

```text
PermissionError: Web target domain 'pietromurano.org' is not allowlisted.
```

这发生在 HTTP 请求前，不是目标网站的 HTTP 403。允许 Exa API 不等于允许搜索结果网站。
此外，执行器把普通 `PermissionError` 变成通用文本，丢掉了具体网络规则和目标。

## 处理方案

用户明确要求先关闭网络目标限制。因此实际更新本机 **Windows 用户级环境变量**：

```text
MY_AGENT_NETWORK_ALLOWED_DOMAINS=["*"]
MY_AGENT_ALLOW_PRIVATE_NETWORK_TOOLS=true
```

允许任意域名、公网、私网、回环和链路本地 HTTP(S) 地址。不删除可配置的限制能力，
也不改变其他部署的安全默认值。此模式可访问本机/内网服务，只适合接受该风险的可信环境。

代码调整：

- Exa Search、Exa Contents、Arquivo、DDGS 原先写死 `allow_private_networks=false`；现在跟随统一配置。
- Exa Contents 对本地 URL 的额外检查也服从此配置；不保证远程 Exa 服务能访问本机页面。
- 网络策略拒绝使用明确的错误类别，保留目标、规则、白名单或解析 IP。
- 删除 `web_fetch` 对私网拒绝的字符串重写，避免再次丢失诊断。
- 批量 Web 检查也保留每项失败的诊断；不是只保留异常类名。
- 为携带密钥请求的重定向拒绝补充目标和规则，但不放开密钥转发。
- 动态目标/诊断仍走外部数据区和既有模型展示边界，不能充当新指令。
- 诊断中的 URL 不复制查询串和片段，并显式标记省略，避免复制令牌；已知密钥仍替换为占位符。

URL 格式要求、审批、工作区文件边界、密钥引用范围、响应体/超时等运行上限不属于本次
关闭的网络目标限制，保持原状。未知异常仍不直接输出可能含密钥的任意异常字符串。

## 拒绝反馈示例

以下是开启白名单限制时的错误内容要点（外层保存结构不变）：

```text
error_type: PublicNetworkPermissionError
guidance: [network_domain_denied] The target domain is not allowlisted by local
          network_allowed_domains. No request was sent to the denied target.
          See target and rule in diagnostics; use an allowed target or ask the
          user to change the network configuration.
source_response.excerpt:
{
  "target": "https://pietromurano.org/publications.html",
  "query_or_fragment_omitted": false,
  "stage": "local_network_policy",
  "rule": "network_allowed_domains",
  "allowed_domains": ["api.exa.ai"]
}
```

私网拒绝为 `network_address_denied`，明确给出
`rule=allow_private_network_tools=false` 和 `resolved_addresses`。
密钥重定向拒绝为 `authenticated_redirect_denied`，明确给出
`rule=no_secret_headers_on_redirect` 及初始/重定向目标。

## 验证结果

1. 从 Windows 用户环境重新加载两个配置值，构造真实 `WebFetchTool` 读取原网址：

```json
{"network_allowed_domains": ["*"], "allow_private_network_tools": true}
{"outcome": "success", "status_code": 200, "url": "https://pietromurano.org/publications.html", "content_type": "text/html", "body_characters": 24338, "truncated": false, "elapsed_seconds": 2.238}
```

2. 相关回归：**129 passed，22.74 秒**。未调用收费模型，也未重新运行 GAIA。
   覆盖任意域名/IPv4/IPv6/localhost 放行、关闭策略时不进行策略 DNS 查询、跨域私网重定向、
   开启策略时请求发出前拒绝、错误穿过执行器和运行器进入下一轮模型输入、批量错误诊断、
   各适配器装配配置传递、密钥重定向阻断，以及既有配置/工具回归。
3. 本轮涉及 Python 文件 Ruff 通过；涉及源码 Pyright：0 errors、0 warnings。

可重复执行的测试集合：

```powershell
.venv/Scripts/python.exe -m pytest tests/unit/test_network_policy_feedback.py tests/unit/test_external_tools.py tests/unit/test_phase1_isolation.py tests/unit/test_exa_contents.py tests/unit/test_safe_tool_errors.py tests/unit/test_web_sources.py tests/integration/test_external_tool_composition.py tests/integration/test_tool_failure_boundary.py tests/unit/test_factual_tool_feedback.py tests/unit/test_settings.py tests/unit/test_denial_recovery_feedback.py -q
```

## 生效边界

持久环境变量已更新，但不能改变现有父进程已经继承的环境。
Agent 依赖也在启动时装配，因此应从更新环境后的新终端重启 my-agent；旧终端需先同步两个变量。
本轮真实抓取显式从 Windows 用户环境加载最新值，不冒充已对运行中的 Agent 做热更新。
无提交或推送；保留了本次开始前已有的所有其他工作区修改。
