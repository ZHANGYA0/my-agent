"""统一工具执行和结果序列化."""

from __future__ import annotations

import json

from jsonschema.exceptions import ValidationError
from jsonschema.validators import validator_for

from my_agent.domain.models import ToolCall
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class ToolExecutionError(RuntimeError):
    """屏蔽具体工具异常类型的统一执行错误."""

    pass


class ToolArgumentsError(ToolExecutionError):
    """模型工具参数不符合公开 JSON Schema."""

    pass


class DefaultToolExecutor:
    """调用注册工具, 并保证返回值能进入 JSON 事件和模型上下文."""

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    async def execute(self, call: ToolCall, context: ToolExecutionContext) -> str:
        """执行调用并把非字符串结果序列化为 JSON."""

        self.validate(call)
        try:
            result = await self._registry.get(call.name).execute(call.arguments, context)
        except Exception as error:
            raise ToolExecutionError(f"{type(error).__name__}: {error}") from error
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, default=str)

    def validate(self, call: ToolCall) -> None:
        """在任何策略判断或工具代码运行前校验模型参数."""

        schema = self._registry.get(call.name).spec.input_schema
        validator = validator_for(schema)(schema)
        errors: list[ValidationError] = sorted(
            validator.iter_errors(call.arguments), key=lambda item: list(item.absolute_path)
        )
        if not errors:
            return
        details = "; ".join(f"{_json_path(error)}: {error.message}" for error in errors)
        raise ToolArgumentsError(f"Invalid arguments for tool {call.name!r}: {details}")


def _json_path(error: ValidationError) -> str:
    parts = [str(part) for part in error.absolute_path]
    return "$" if not parts else "$." + ".".join(parts)
