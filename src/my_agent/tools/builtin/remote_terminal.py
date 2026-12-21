"""A terminal capability bound to an injected isolated execution environment."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from my_agent.domain.models import RiskLevel, ToolSideEffect, ToolSpec
from my_agent.tools.protocol import ToolExecutionContext

TerminalExecutor = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class RemoteTerminalTool:
    """No host shell fallback: the trusted adapter owns the destination."""

    def __init__(self, execute: TerminalExecutor, *, managed_jobs_available: bool = False) -> None:
        self._execute = execute
        self._managed_jobs_available = managed_jobs_available

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="terminal_exec",
            description=(
                "Execute a bash command only in the assigned isolated task container. "
                "Use commands to inspect, edit files, run programs and validate work. "
                "cwd is a container path; omitted cwd uses the task default. Commands do "
                "not share shell state: use explicit cwd or persistent files. "
                + (
                    "For long jobs use terminal_start, then terminal_wait with the returned "
                    "job_id and cursor. "
                    if self._managed_jobs_available
                    else ""
                )
                + "Timeout does not prove a side effect was rolled back: inspect before retrying. "
                "Long output is saved; use tool_result_read/search when delivery is partial. "
                "No access to the host project, credentials or Docker socket is granted."
            ),
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "command": {"type": "string", "minLength": 1},
                    "cwd": {"type": "string", "pattern": "^/"},
                    "timeout_seconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 590,
                        "default": 120,
                    },
                },
                "required": ["command"],
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            side_effect_type=ToolSideEffect.PROCESS,
            resource_scopes=["terminal:assigned_environment"],
            timeout_seconds=600,
            max_result_bytes=65_536,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await self._execute(
            {
                "command": arguments["command"],
                "cwd": arguments.get("cwd"),
                "timeout_seconds": arguments.get("timeout_seconds", 120),
                "run_id": str(context.run_id),
                "idempotency_key": context.idempotency_key,
            }
        )
