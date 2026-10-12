# DDGS Bing 搜索接入与验证记录（2026-10-08）

## 目标与边界

在无法使用银行卡开通 Brave/Tavily 的条件下，为现有 `web_search` 增加无需账号或密钥的 DDGS Bing 来源。保持 `web_search` 的标题、URL、摘要契约及现有 `web_fetch` 分工；保留 SearXNG 配置，不改变默认网络域名白名单或 R2 审批。DDGS 访问 Bing 公开搜索页，不是微软已退役的官方 Bing Search API，因此外部可用性必须单独验证。

## 实施过程

1. 在 `pyproject.toml` 加入 `ddgs>=9.16,<10` 并更新 `uv.lock`；当前锁定版本为 9.16.0。
2. 新增 `DdgsBingSearchClient`，固定 `backend="bing"`，先按现有网络策略检查 `www.bing.com`，再把 DDGS 结果清洗并映射到 `WebSearchResult`。不自动抓取结果网页，也不把搜索结果 URL 视作获准访问的域名。
3. 新增显式配置 `MY_AGENT_WEB_SEARCH_BACKEND=ddgs_bing`。原有 `MY_AGENT_WEB_SEARCH_ENDPOINT` 在未显式指定后端时继续选择 SearXNG；显式选择 SearXNG 时必须提供 endpoint。未配置任何搜索后端时仍不注册 `web_search`，避免把不稳定的公共搜索访问无声设为默认能力。
4. GAIA 运行器新增 `--web-search-backend ddgs_bing`；评测专用 `--approve-web-reads` 只在固定 HTTPS Bing 搜索目标、纯网络读取的原有审批条件满足时批准该搜索调用。manifest 记录后端选择，不记录密钥。
5. 新增单元测试覆盖结果清洗、数量边界、非法 URL 过滤、域名白名单拒绝、组合根注册和评测审批；新增 `scripts/verify_ddgs_bing.py` 记录真实查询的耗时、状态和少量结果元数据。

## 验证结果

- 相关测试：`uv run --extra dev python -m pytest tests/unit/test_web_sources.py tests/unit/test_settings.py tests/integration/test_external_tool_composition.py tests/unit/test_gaia_public_eval.py -q`，**30 passed**。
- 全项目回归：`uv run --extra dev python -m pytest -q`，**371 passed、9 skipped**。
- 修改文件的 Ruff 检查和主要实现文件的 Pyright 检查均为 **0 错误**。
- GAIA 运行器对官方 validation 数据做了 **1 题 dry-run**，manifest 显示 `web_search_backend=ddgs_bing`、`web_search_configured=true`；这只验证配置与选择流程，**不是端到端答题成绩**。现场：`D:\my-agent\workspace\verification\gaia-ddgs-dry-run-20261008\manifest.json`，SHA-256 `F71000E7F80F6FD2DF24ADE1078024E53322C8105C97A0C2489B5D8DEDEC9C4B`。
- 真实搜索先有一次单次 Bing 查询成功（3 个 Python 官网结果，约 29 秒），随后通过新适配器的同类查询在 35 秒内超时。固定 30 秒的 3 类独立查询中：英文技术查询成功（3 个结果、22.14 秒）；中文官网查询超时（30.06 秒）；带 `site:` 的事实查询超时（30.04 秒）。现场：`D:\my-agent\workspace\verification\ddgs-bing-2026-10-08.json`，SHA-256 `ED4F319E31935EA9CE2B1155C5E999F79D6E0BA6176C4E2A1D545535EBB71DAC`。
- 将中文官网查询延长到 60 秒仍超时。额外测试 DDGS 的 Brave、Google 来源均未返回结果；此前默认自动来源 Startpage 超时、DuckDuckGo 未返回结果。这里没有引入未验证的自动轮换。

## 结论与剩余风险

**接入代码与工具契约已通过测试，但当前网络下的真实 DDGS Bing 可用性未通过。** 它可作为显式选择的试验性无密钥后端，不能宣称是可靠的 GAIA 搜索基线，也不能据此推断 Agent 正确率会提升。因此本轮没有运行完整 GAIA 或报告新正确率。失败是外部搜索超时，不是模型答案错误；后续评测必须分别统计搜索失败、审批暂停和模型答错。

DDGS 是同步库，适配器用线程避免阻塞 Agent 事件循环，并用外层超时及时给出工具错误；超时不能立即杀掉底层线程，该线程可能短暂继续运行。这是公共网页抓取后端的额外资源风险，当前没有通过复杂的子进程隔离来掩盖或放大其可靠性。若需要稳定、可重复的能力评测，下一步应先取得可靠的结构化搜索服务，或由用户明确接受公共抓取后端的失败率和耗时。

本记录的 Git 基点为 `a186cba8fb059f48a4d83254a3fcd5a5b550616d`；执行时工作树本来已有其他未提交改动，因此基点不能单独重建完整现场。本轮未修改这些无关改动，也未创建银行卡、付费订阅或 API 密钥。
