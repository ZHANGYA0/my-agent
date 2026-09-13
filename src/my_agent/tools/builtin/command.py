"""通过 SandboxBackend 执行单个程序的 R2 工具."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from my_agent.domain.models import RiskLevel, ToolSideEffect, ToolSpec
from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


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
            output_schema={
                "type": "object",
                "properties": {
                    "exit_code": {"type": "integer"},
                    "stdout": {"type": "string"},
                    "stderr": {"type": "string"},
                    "timed_out": {"type": "boolean"},
                    "truncated": {"type": "boolean"},
                },
                "required": ["exit_code", "stdout", "stderr", "timed_out", "truncated"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            supports_idempotency=False,
            side_effect_type=ToolSideEffect.PROCESS,
            resource_scopes=["workspace:read", "workspace:write", "process:execute"],
            timeout_seconds=600,
            max_result_bytes=1_000_000,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        # cwd 先组合为候选路径, 最终边界检查由 SandboxBackend 统一执行.
        await context.report_progress(
            ToolProgress(completed=0, total=1, unit="command", message="started")
        )
        result = await self._sandbox.execute(
            CommandRequest(
                executable=str(arguments["executable"]),
                arguments=[str(value) for value in arguments.get("arguments", [])],
                cwd=context.workspace / Path(str(arguments.get("cwd", "."))),
                timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            )
        )
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="command", message="finished")
        )
        return result.model_dump()
