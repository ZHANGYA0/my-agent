# 测试策略

测试不只验证函数是否返回预期值，还要验证模块边界和恢复语义。

## 本地命令

```powershell
uv sync --extra dev
uv run ruff check .
uv run pyright
uv run pytest
```

## 测试分层

- `tests/unit`：循环、批准恢复、拒绝、路径边界和策略。
- `tests/contract`：同一 `EventStore` 行为在内存与 SQLite adapter 上一致。
- `tests/architecture`：第三方框架不能渗入核心目录。
- `tests/integration`：从 HTTP 输入穿过组合根、循环、数据库直到最终输出。

模型循环测试使用脚本化 Provider，不调用真实 LLM，因此快速、确定、免费。真实模型评测是另一层，
不能用随机在线调用替代单元测试。

## 对照评测

自研 Runtime 与 OpenAI Agents SDK 对照组必须使用配对任务：相同输入、模型版本、工具、预算和环境。
至少记录：

- 任务成功率与结果正确性；
- 工具选择、参数和副作用是否正确；
- 总耗时、模型耗时、工具耗时、Token 和费用；
- 暂停恢复是否成功、是否重复副作用；
- 失败是否可定位、证据是否完整；
- 人工评分与评分依据。

只比较最终文本会掩盖执行错误；只比较 Trace 漂亮程度也不能证明 Agent 更好用。

## 新模块的完成标准

新增 adapter 至少要有正常路径、错误路径、边界输入和契约测试。改变事件语义时必须有旧事件重放
测试。改变权限时必须证明风险等级不会被 Prompt 或工具返回值绕过。
