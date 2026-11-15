"""通过 SandboxBackend 执行单个程序的 R2 工具."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from my_agent.domain.models import RiskLevel, ToolSideEffect, ToolSpec
from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class RunCommandTool:
    """模型只能提供 executable 和参数数组, 不能直接提供 shell 字符串."""

    def __init__(
        self,
        sandbox: SandboxBackend,
        *,
        network_access: Literal["disabled", "unknown"] = "unknown",
    ) -> None:
        self._sandbox = sandbox
        self._network_guidance = _network_guidance(network_access)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="run_command",
            description=(
                "Run one executable without a shell after R2 approval. Arbitrary programs "
                "can have side effects. Shells (bash/sh/PowerShell) and recognized "
                "high-risk commands require run_high_risk_command instead; for bounded "
                "calculation, use python3 with a -c argument or calculate." + self._network_guidance
            ),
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
                    "stdout_ref": {"type": ["string", "null"]},
                    "stderr_ref": {"type": ["string", "null"]},
                    "stdout_total_bytes": {"type": ["integer", "null"]},
                    "stderr_total_bytes": {"type": ["integer", "null"]},
                    "capture_error": {"type": ["string", "null"]},
                    "recoverable": {"type": "boolean"},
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
        executable = Path(str(arguments["executable"])).name.casefold()
        values = [str(value) for value in arguments.get("arguments", [])]
        if _requires_high_risk_tool(executable, values):
            raise PermissionError(
                "This command requires run_high_risk_command and two explicit confirmations."
            )
        return await _execute_command(self._sandbox, arguments, context)


class RunHighRiskCommandTool:
    """显式 R3 命令入口, Runtime 会强制两次审批。"""

    def __init__(
        self,
        sandbox: SandboxBackend,
        *,
        network_access: Literal["disabled", "unknown"] = "unknown",
    ) -> None:
        self._sandbox = sandbox
        self._network_guidance = _network_guidance(network_access)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="run_high_risk_command",
            description=(
                "Run a command that commits, pushes, installs, deletes, or otherwise makes "
                "high-impact local/external changes. Always requires two confirmations."
                + self._network_guidance
            ),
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
            output_schema=RunCommandTool(self._sandbox).spec.output_schema,
            risk_level=RiskLevel.R3_DESTRUCTIVE,
            has_side_effects=True,
            supports_idempotency=False,
            side_effect_type=ToolSideEffect.PROCESS,
            resource_scopes=["workspace:write", "process:execute", "external:write"],
            timeout_seconds=600,
            max_result_bytes=1_000_000,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await _execute_command(self._sandbox, arguments, context)


def _network_guidance(network_access: Literal["disabled", "unknown"]) -> str:
    if network_access == "disabled":
        return (
            " This command sandbox has no network access, including DNS, HTTP and package "
            "downloads. Do not fetch URLs using Python, curl or other commands. Use approved "
            "web_fetch/web_download tools, then process the saved workspace files locally."
        )
    if network_access != "unknown":
        raise ValueError("Unknown command network capability.")
    return (
        " Command network availability depends on the execution environment; it is not guaranteed."
    )


async def _execute_command(
    sandbox: SandboxBackend,
    arguments: dict[str, Any],
    context: ToolExecutionContext,
) -> dict[str, Any]:
    # cwd 先组合为候选路径, 最终边界检查由 SandboxBackend 统一执行.
    await context.report_progress(
        ToolProgress(completed=0, total=1, unit="command", message="started")
    )
    result = await sandbox.execute(
        CommandRequest(
            executable=str(arguments["executable"]),
            arguments=[str(value) for value in arguments.get("arguments", [])],
            cwd=context.workspace / Path(str(arguments.get("cwd", "."))),
            timeout_seconds=float(arguments.get("timeout_seconds", 30)),
            capture_run_id=context.run_id,
        )
    )
    await context.report_progress(
        ToolProgress(completed=1, total=1, unit="command", message="finished")
    )
    return result.model_dump()


def _requires_high_risk_tool(executable: str, arguments: list[str]) -> bool:
    lowered = [value.casefold() for value in arguments]
    if executable in {"rm", "rmdir", "del", "erase"}:
        return True
    if executable in {
        "sh",
        "bash",
        "zsh",
        "fish",
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
    }:
        return True
    if executable in {"git", "git.exe"}:
        subcommand = _git_subcommand(lowered)
        return subcommand not in {
            None,
            "diff",
            "status",
            "log",
            "show",
            "grep",
            "rev-parse",
            "ls-files",
            "ls-tree",
            "blame",
            "cat-file",
            "help",
            "version",
        }
    if executable in {"pip", "pip.exe", "uv", "uv.exe", "npm", "npm.cmd", "pnpm", "yarn"}:
        return any(
            value in {"add", "install", "uninstall", "remove", "sync", "publish"}
            for value in lowered
        )
    if executable in {"python", "python.exe", "python3", "python3.exe", "py", "py.exe"}:
        return (
            len(lowered) >= 3
            and lowered[:2] == ["-m", "pip"]
            and any(value in {"install", "uninstall"} for value in lowered[2:])
        )
    return False


def _git_subcommand(arguments: list[str]) -> str | None:
    index = 0
    while index < len(arguments):
        value = arguments[index]
        if value in {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env"}:
            index += 2
            continue
        if value.startswith(("-c", "-C")) and len(value) > 2:
            index += 1
            continue
        if value.startswith(("--git-dir=", "--work-tree=", "--namespace=", "--config-env=")):
            index += 1
            continue
        if value in {
            "--no-pager",
            "--paginate",
            "--bare",
            "--literal-pathspecs",
            "--no-optional-locks",
            "--no-replace-objects",
        }:
            index += 1
            continue
        # Unknown global flags or aliases are not certified as a read-only Git command.
        return value if not value.startswith("-") else "unknown"
    return None
