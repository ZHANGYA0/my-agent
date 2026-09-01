"""最小 Agent 调试入口. 直接调用 CLI 的 run 方法."""

from __future__ import annotations

from my_agent.apps.cli import run

# 修改这里即可调试不同任务. Provider、模型和 API Key 从 `.env` 读取.
PROMPT = "请调用 echo 工具, 将 debug-agent-entry 原样返回"
# PROMPT = "请介绍一下自己"


if __name__ == "__main__":
    # Typer 命令函数也是普通 Python 函数. 显式传入全部参数, 避免使用 Typer 的 Option 默认对象.
    run(PROMPT, provider=None, model=None, show_events=True)
