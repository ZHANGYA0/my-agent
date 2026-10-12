# Exa 搜索后端接入记录（2026-10-08）

## 背景与目标

原 `web_search` 可选 SearXNG 或 DDGS/Bing。后者通过公开搜索页面取得结果，先前 GAIA 验证中遇到较多搜索失败。此次将 Exa Search API 作为推荐后端，同时保留旧配置兼容，不改变 Agent 的 `web_search` 输入、输出和 R2 审批边界。

## 实现

按用户要求先执行 `npx skills use https://github.com/exa-labs/agent-skills --skill build-with-exa`，完整读取它生成的 `SKILL.md` 及 Search、Raw HTTP、Common Mistakes 参考；随后执行 `npx skills add exa-labs/agent-skills --skill build-with-exa`，技能安装在项目 `.agents/skills/build-with-exa/`。该技能确认：已有独立 LLM 的 Web 搜索工具应使用 `/search`，默认选 `auto` 和 bare `highlights: true`，不应默认叠加 summary、category、域名过滤或 freshness 字段。本项目的 `max_results` 是已存在的工具参数和明确的产品边界，因此映射到 `numResults`，不是无目的地设置默认参数。

1. 新增 `ExaSearchClient`：固定向 `https://api.exa.ai/search` 发起 POST，请求体使用 `type=auto`、`numResults` 和 `contents.highlights=true`；通过 `x-api-key` 请求头鉴权。不引入 Exa SDK，复用现有 HTTPX 依赖。
2. 请求前检查 `api.exa.ai` 是否命中网络白名单且解析到公网；不跟随重定向。响应体限制 1 MB；只接收合法 HTTP(S) 结果 URL，清理标题与摘要中的 HTML，并限制字段长度。错误信息不包含 Exa 响应正文或密钥。
3. 配置新增 `EXA_API_KEY`、`MY_AGENT_EXA_API_KEY`／`settings.json` 的 `exa_api_key`，使用 `SecretStr`；两个环境变量同时存在时项目变量优先。显式 `web_search_backend=exa` 时必须有非空密钥；未指定后端时，有 SearXNG endpoint 仍选 SearXNG，否则有 Exa key 则自动选 Exa。`ddgs_bing` 保留为显式兼容选项。
4. GAIA runner 可指定 `--web-search-backend exa`，评测专用网页读取审批会识别固定 Exa HTTPS 目标；manifest 只记录后端，不记录密钥。
5. Exa 官方 Search API 当前没有与通用工具 `language` 参数对应的过滤字段。Exa adapter 保持原查询，不静默改写查询词；文档明确该参数对 Exa 不生效。

## 验证现场

- 官方接口依据：[Exa Search API](https://exa.ai/docs/reference/search)。
- 定向测试覆盖 Exa 请求结构、鉴权头、结果清洗、非法 URL、白名单拒绝、HTTP 错误脱敏、无效 JSON、缺失结果列表、超大响应、配置解析、工具注册与 GAIA 审批。
- 完整测试集：`PYTHONPATH=. uv run pytest -q --tb=short`，**382 passed, 9 skipped**（115.69 秒）。
- Ruff 与 Pyright 针对修改范围通过。
- 安装技能之后，Exa 相关的定向测试 **39 passed**，Ruff 和 Pyright 均通过；`git diff --check` 无空白错误。
- 真实 Exa 搜索：用户确认其提供的值是 API key 后，写入 Windows 用户级 `EXA_API_KEY`，并将 `MY_AGENT_NETWORK_ALLOWED_DOMAINS` 设为 `["api.exa.ai"]`；未在记录或终端输出中打印密钥。使用当前 `Settings` 与 `ExaSearchClient` 调用 `search("Exa Search API official documentation", max_results=1, language=None, timeout_seconds=30)`，输出 `backend=exa`、`result_count=1`，首个结果 URL 为 `https://exa.ai/docs/reference/search-api-guide`。这证明当前密钥、网络、请求与响应映射可用；不代表搜索质量评测或完整 Agent 任务成绩。
- 再以真实 Exa 请求调用当前 `WebSearchTool.execute`：输出 `tool=web_search`、`results=1`、`snippet_chars=1627`、`source_references=1`。这验证了 highlights 到工具结果及来源引用的端到端映射；该测试直接调用工具，不代表已经经过真实模型选择与 R2 审批流程。
- 用户提供的密钥曾出现在聊天内容中，建议在 Exa 控制台轮换。轮换后必须更新用户级环境变量并重新做真实请求。独立检查显示用户级变量已保存，但当前 Codex 派生的新 shell 的进程环境尚未继承；重新启动 Codex／终端后才会自动读取新用户环境变量。本次真实验证在命令内从用户级环境变量加载，不修改项目配置文件。

## 密钥与运行说明

用户级配置示例：

```json
{
  "exa_api_key": "仅在本机填写，不提交到代码库",
  "network_allowed_domains": ["api.exa.ai"]
}
```

每次搜索仍经 R2 审批；搜索结果 URL 不自动获得网页读取权限。`web_fetch` 对目标页面仍执行独立白名单检查与审批。Exa API 用量可能计费，真实验证只需执行一条低量查询。
