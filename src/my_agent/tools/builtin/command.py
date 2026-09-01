"""通过 SandboxBackend 执行单个程序的 R2 工具."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.protocol import ToolExecutionContext


class RunCommandTool:
    """模型只能提供 executable 和参数数组, 不能直接提供 shell 字符串."""

    def __init__(self, sandbox: SandboxBackend) -> None:
        self._sandbox = sandbox

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="run_command",
            description="Run one executable without a shell inside the workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "executable": {"type": "string"},
                    "arguments": {"type": "array", "items": {"type": "string"}},
                    "cwd": {"type": "string"},
                    "timeout_seconds": {"type": "number", "minimum": 0.1, "maximum": 600},
                },
                "required": ["executable"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            supports_idempotency=False,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        # cwd 先组合为候选路径, 最终边界检查由 SandboxBackend 统一执行.
        result = await self._sandbox.execute(
            CommandRequest(
                executable=str(arguments["executable"]),
                arguments=[str(value) for value in arguments.get("arguments", [])],
                cwd=context.workspace / Path(str(arguments.get("cwd", "."))),
                timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            )
        )
        return result.model_dump()
