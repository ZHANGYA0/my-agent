"""最小只读工具, 用于演示和端到端循环验证."""

from __future__ import annotations

from typing import Any

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.tools.protocol import ToolExecutionContext


class EchoTool:
    """原样返回文本, 不产生外部副作用."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="echo",
            description="Return the provided text unchanged.",
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
                "additionalProperties": False,
            },
            output_schema={"type": "string"},
            risk_level=RiskLevel.R0_READ_ONLY,
            max_concurrency=8,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del context
        return str(arguments["text"])
