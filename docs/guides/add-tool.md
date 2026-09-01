# 增加工具

工具由公开说明 `ToolSpec` 和执行函数组成。模型看到的是名称、描述和 JSON Schema；Runtime 看到的
还包括风险等级。

## 示例

```python
class CurrentTimeTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="current_time",
            description="Return the current UTC time.",
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
        )

    async def execute(self, arguments, context):
        return datetime.now(UTC).isoformat()
```

在组合根的 `ToolRegistry` 中注册，并添加测试。

## 风险等级

| 等级 | 示例 | 默认行为 |
|---|---|---|
| R0 | 读取文件、纯计算 | 自动允许 |
| R1 | 写工作区文件 | 本地策略默认允许，可关闭 |
| R2 | 执行命令、发外部请求、发消息 | 要求批准 |
| R3 | 删除、覆盖关键数据、资金操作 | 要求批准，未来增加二次确认 |

## 工具设计准则

- 一个工具做一件可审计的事，参数尽量结构化。
- Schema 禁止额外字段，减少模型误传参数。
- 文件路径必须经过工作区边界校验。
- 具有外部副作用的工具应支持幂等键，避免恢复时重复执行。
- 输出应大小受限；大文件返回引用和摘要，不要全部塞回上下文。
- 不要依靠描述中的“请勿危险操作”做安全控制，风险策略必须在代码中执行。
