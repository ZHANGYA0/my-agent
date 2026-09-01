# OpenAI Agents SDK 对照组

这个目录不是主 Runtime 的依赖，而是同题对照组。它用于回答一个非常具体的问题：
在相同模型、工具、任务和预算下，自研 Runtime 是否真的带来了更高的成功率、可控性或可解释性？

安装并运行：

```powershell
uv sync --extra baseline
uv run python baselines/openai_agents/runner.py "Use echo to return hello"
```

对照实验必须保存模型、工具定义、输入、输出、耗时、Token、错误和人工评分。不要把
SDK 的 Trace 和自研事件直接当作同一种指标；先归一化成统一评测记录。
