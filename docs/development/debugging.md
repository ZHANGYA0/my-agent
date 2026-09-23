# 调试指南

项目提供一个最小 Python 调试入口：`scripts/debug_agent.py`。

它不重复实现任何运行逻辑，直接调用 `src/my_agent/apps/cli.py` 中注册给 Typer 的 `run()`：

```python
from my_agent.apps.cli import run

run(PROMPT, provider=None, model=None, show_events=True)
```

## 运行

虚拟环境已激活时：

```powershell
python scripts/debug_agent.py
```

修改测试任务只需要编辑脚本顶部：

```python
PROMPT = "请调用 echo 工具返回 hello"
```

Provider、模型、API Key、数据库、工作区和输出行为全部复用正式 CLI，与执行 `my-agent run` 一致。

## VS Code/Cursor

项目已经提供 `.vscode/launch.json`：

1. 打开“运行和调试”。
2. 选择 `Debug Agent (current .env)`。
3. 按 F5。

## 推荐断点

- `apps/cli.py::run()`：从正式 CLI 入口开始跟踪。
- `runtime/loop.py::AgentLoop._continue()`：查看多轮状态机。
- `models/providers/openai.py::OpenAIResponsesProvider.generate()`：查看 DeepSeek 请求和响应。
- `policy/default.py::DefaultPolicyEngine.evaluate()`：查看工具权限判断。
- `tools/executor.py::DefaultToolExecutor.execute()`：查看工具执行。
- `runtime/reducer.py::reduce_events()`：查看事件如何重建状态。

如果想离线调试，把 `~/.my-agent/settings.json` 的 `provider` 或环境变量 `MY_AGENT_PROVIDER` 临时改为 `demo`，并将 `PROMPT` 改为：

```python
PROMPT = "/echo offline-debug"
```
