# 模块职责与依赖规则

## 模块清单

| 模块 | 只负责什么 | 不应该知道什么 |
|---|---|---|
| `domain` | 稳定领域模型和事件名称 | Provider SDK、Web、数据库 |
| `runtime` | 多轮推进、停止、暂停、恢复 | HTTP、SQL、厂商对象 |
| `context` | 将状态变成模型请求；压缩上下文 | 工具如何执行 |
| `models` | Provider 协议和格式转换 | 业务 API |
| `tools` | 工具发现、校验与执行 | 模型厂商 |
| `policy` | 风险判断、允许、拒绝、要求批准 | 工具内部实现 |
| `sandbox` | 隔离执行协议 | Agent 循环 |
| `storage` | 事件持久化 | 为什么产生事件 |
| `memory` | 可检索长期记忆协议 | 当前 run 的推进 |
| `application` | 组合一次业务用例 | 基础设施细节 |
| `apps` | CLI/HTTP 输入输出 | 核心决策 |
| `composition` | 选择并装配具体实现 | 业务逻辑 |

## 允许的依赖方向

核心层可以依赖 `domain` 和抽象 Protocol。Adapter 可以依赖核心层和第三方库。反方向不允许。

```text
apps → application → runtime → domain
                     ↘ ports
adapters ─────────────→ ports/domain
composition → 所有模块（只负责装配）
```

架构测试会扫描核心目录的 import，阻止 `openai`、`fastapi`、`sqlalchemy` 和 `agents` 渗入。

## 模块升级示例

把 OpenAI 换成本地 OpenAI-compatible 模型时：

1. 新增一个实现 `ModelProvider` 的 adapter。
2. 在组合根增加配置分支。
3. 运行 Provider 契约测试和配对评测。

不需要修改 `AgentLoop`、工具、权限或事件存储。若必须修改，说明协议抽象不完整，应先记录架构
决策，而不是直接把特殊判断塞进循环。

## 公共协议的兼容规则

- 新字段优先使用有默认值的可选字段。
- 事件 Payload 的破坏性变更必须提升 `schema_version` 并提供迁移/重放兼容。
- Provider 的原始响应不得进入核心状态；只保留可序列化、跨 Provider 的语义。
- 工具名称和 JSON Schema 是公开契约，更改前应按 API 版本管理。
