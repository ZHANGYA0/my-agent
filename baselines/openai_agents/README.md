# OpenAI Agents SDK 对照组

这个目录不是主 Runtime 的依赖，而是同题对照组。它用于回答一个非常具体的问题：
在相同模型、工具、任务和预算下，自研 Runtime 是否真的带来了更高的成功率、可控性或可解释性？

安装并运行：

```powershell
uv sync --extra baseline
uv run --extra baseline python baselines/openai_agents/runner.py `
  "Use echo to return hello" --task-id echo-hello --model gpt-5-mini
```

runner 输出一条普通 JSON 记录，包含模型、输入、最终输出、完整 trajectory、耗时、Token 和人工介入数。
对照实验必须使用与自研 Runtime 相同的模型、提示词、工具、环境、预算和成功条件。不要把 SDK Trace
和自研事件直接当作同一种指标；报告只比较归一化后的结果与证据。

没有 OpenAI Key 时，也可以通过同一个 DeepSeek Responses 兼容接口验证 SDK：

```powershell
uv run --extra baseline python baselines/openai_agents/runner.py `
  "Reply with exactly: SDK_OK" --task-id sdk-smoke --provider deepseek
```

此方式从被 Git 忽略的 `.env` 读取 `MY_AGENT_DEEPSEEK_API_KEY`，不把密钥放在命令行中，并显式关闭
OpenAI Agents SDK tracing。运行 Phase 0B 的 5 条同条件配对评测：

```powershell
uv run --extra baseline python -m scripts.run_phase0b_paired_eval
```
