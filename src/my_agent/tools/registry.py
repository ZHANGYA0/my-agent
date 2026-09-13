"""运行时工具注册表."""

from __future__ import annotations

from jsonschema.validators import validator_for

from my_agent.domain.models import ToolIdempotency, ToolSpec
from my_agent.tools.protocol import AgentTool


class ToolRegistry:
    """维护工具名到实现的唯一映射, 防止同名工具静默覆盖."""

    def __init__(self, tools: list[AgentTool] | None = None) -> None:
        self._tools: dict[str, AgentTool] = {}
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: AgentTool) -> None:
        """注册工具, 同名时立即失败."""

        name = tool.spec.name
        if name in self._tools:
            raise ValueError(f"Tool {name!r} is already registered.")
        validator_for(tool.spec.input_schema).check_schema(tool.spec.input_schema)
        if tool.spec.output_schema:
            validator_for(tool.spec.output_schema).check_schema(tool.spec.output_schema)
        if (
            tool.spec.retry.max_attempts > 1
            and tool.spec.has_side_effects
            and tool.spec.idempotency == ToolIdempotency.NONE
        ):
            raise ValueError(f"Tool {name!r} cannot retry a non-idempotent side effect.")
        self._tools[name] = tool

    def get(self, name: str) -> AgentTool:
        """按模型返回的工具名查找实现."""

        try:
            return self._tools[name]
        except KeyError as error:
            raise KeyError(f"Unknown tool: {name}") from error

    def specs(self) -> list[ToolSpec]:
        """只把公开说明交给模型, 不暴露 Python 执行对象."""

        return [tool.spec for tool in self._tools.values()]
