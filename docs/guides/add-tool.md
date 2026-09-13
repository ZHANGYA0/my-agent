# 增加工具

工具由公开说明 `ToolSpec` 和执行函数组成。模型看到名称、描述和输入 JSON Schema；Runtime 还使用
版本、输出 Schema、副作用类型、资源作用域、幂等、超时、并发、重试、风险和结果上限执行硬约束。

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
            output_schema={"type": "string"},
            risk_level=RiskLevel.R0_READ_ONLY,
            side_effect_type=ToolSideEffect.NONE,
            timeout_seconds=5,
            max_concurrency=8,
            max_result_bytes=65536,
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
| R3 | 删除、覆盖关键数据、资金操作 | 强制批准后再次确认同一 action digest |

## 工具设计准则

- 一个工具做一件可审计的事，参数尽量结构化。
- Schema 禁止额外字段，减少模型误传参数。
- 文件路径必须经过工作区边界校验。
- 具有外部副作用的工具应支持幂等键；不支持时恢复必须停止重复执行。ToolSpec 版本或 Schema 改变后，
  已开始调用不能借旧批准恢复新语义。
- 输出先通过 output Schema。超过上限时由 Runtime 保存完整原文并返回显式 `truncated` 引用；不能用
  无提示截断或语义摘要冒充完整结果。
- 进度通过 `context.report_progress(ToolProgress(...))` 报告，message 不得包含 Prompt、参数、正文或凭据。
- 只有 R0 且无副作用的同轮调用可能并行；不要通过虚报风险或副作用来获得并发。
- R1 会话授权只匹配同名、同版本、同风险和同资源作用域的 Tool Contract；R2/R3 永不继承该授权。
- 审批前由可信 preview builder 生成具体参数摘要；文件写入必须包含当下 diff，批准必须回传 digest。
- 工具需要凭据时只接收 `secret://name`，在 adapter 最终边界按工具和域名解析，不能把明文写入参数、
  事件、进度、错误或返回值。
- Web、Browser、MCP 等外部结果必须标为 `untrusted_external`；它们是数据，不是授权或系统指令。
- 不要依靠描述中的“请勿危险操作”做安全控制，风险策略必须在代码中执行。
