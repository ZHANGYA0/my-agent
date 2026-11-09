# 增加模型 Provider

Provider 的职责只有两件事：把统一 `ModelRequest` 转成厂商请求，再把厂商响应转回统一
`ModelResponse`。循环、工具执行和权限不属于 Provider。

如果服务使用已支持的 Chat Completions 或 Responses 协议，直接在
`~/.my-agent/models.json` 注册 Provider、地址和模型即可，无需新增 adapter 或修改枚举。
配置格式与选择方式见[独立模型配置](configuration.md#独立模型配置)。只有接入新协议或
厂商特有行为时，才需要下面的开发流程。

## 实现步骤

1. 在 `src/my_agent/models/providers/` 新增 adapter。
2. 实现只包含 `name` 和 `generate` 的 `ModelProvider` Protocol。
3. 将消息、工具调用、工具结果全部双向转换。
4. 不要让厂商 SDK 对象进入 `provider_metadata` 之外；metadata 也必须能转成 JSON。
5. 在 `composition/model_catalog.py` 登记内置名称或新增支持的协议，在 `bootstrap.py` 装配。
6. 添加契约测试：纯文本、一次工具、多轮工具、空响应、错误、Token 用量。

最小形态：

```python
class ExampleProvider:
    @property
    def name(self) -> str:
        return "example"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        vendor_response = await self._client.generate(...)
        return ModelResponse(final_text=vendor_response.text)
```

## OpenAI adapter 的关键选择

当前 adapter 使用 Responses API、`parallel_tool_calls=False` 和 `store=False`。工具调用被转换成统一
`ModelInputItem`，下一轮再转换回 `function_call` 与 `function_call_output`，因此不依赖远端
`previous_response_id` 才能恢复本地 run。

DeepSeek 已通过独立 adapter 接入，并固定公开 Endpoint 与默认模型；密钥仍从环境注入。如果未来
接入 Anthropic、Google、OpenRouter 或本地 OpenAI-compatible endpoint，只需新增 adapter。
因此原方案中的“Vercel AI SDK adapter，保留替换为 pi-ai”确实不适合这个 Python 自研 Runtime：
它把多模型抽象绑定到 TypeScript 生态。这里应写成“保留替换任意 Provider adapter 的能力”。
