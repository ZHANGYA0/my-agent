"""Managed background jobs over an explicitly injected assigned terminal port."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import shlex
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any

from my_agent.domain.models import RiskLevel, ToolIdempotency, ToolSideEffect, ToolSpec
from my_agent.tools.builtin.remote_terminal import RemoteTerminalTool, TerminalExecutor
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class ManagedTerminalJobs:
    def __init__(self, execute: TerminalExecutor) -> None:
        self._execute = execute
        self._source = (
            Path(__file__).with_name("managed_jobs_worker.py").read_text(encoding="utf-8")
        )

    async def _rpc(self, request: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        request = {**request, "scope": hashlib.sha256(str(context.run_id).encode()).hexdigest()}
        if request["operation"] == "start":
            request["worker_source"] = self._source
        encoded = base64.b64encode(json.dumps(request).encode()).decode()
        result = await self._execute(
            {
                "command": f"python3 -c {shlex.quote(self._source)} {shlex.quote(encoded)}",
                "cwd": None,
                "timeout_seconds": 5,
                "run_id": str(context.run_id),
                "idempotency_key": context.idempotency_key,
            }
        )
        try:
            if result.get("timed_out") or result.get("exit_code") != 0:
                raise ValueError("No confirmed observation")
            return json.loads(result["stdout"])
        except (ValueError, KeyError, TypeError):
            return {
                "status": "unknown",
                "running": None,
                "exit_code": None,
                "new_output": "",
                "next_cursor": request.get("cursor"),
                "matched": False,
                "reason": "observation_unavailable",
            }

    async def start(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        # The call identity survives recovery. An uncertain launch must never be replayed
        # under a freshly allocated job identity.
        if not context.idempotency_key:
            raise ValueError("Managed start requires a durable execution identity.")
        job_id = hashlib.sha256(context.idempotency_key.encode()).hexdigest()[:32]
        result = await self._rpc(
            {
                "operation": "start",
                "job_id": job_id,
                "command": arguments["command"],
                "cwd": arguments.get("cwd"),
            },
            context,
        )
        return {"job_id": job_id, **result}

    async def wait(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        started = monotonic()
        deadline = min(
            context.wait_deadline_at
            or datetime.now(UTC) + timedelta(seconds=arguments["max_wait_seconds"]),
            datetime.now(UTC) + timedelta(seconds=590),
        )
        request = {**arguments, "operation": "observe"}
        output: list[str] = []
        next_progress = started + 5
        while True:
            result: dict[str, Any]
            # Even an expired restored wait makes one observation; it does not get
            # another waiting window or infer liveness from an old observation.
            try:
                # A transport stall must not extend the persisted observation window.
                remaining = (deadline - datetime.now(UTC)).total_seconds()
                async with asyncio.timeout(max(0.001, min(5, remaining))):
                    result = await self._rpc(request, context)
            except TimeoutError:
                result = {
                    "status": "timeout",
                    "running": None,
                    "exit_code": None,
                    "new_output": "",
                    "next_cursor": request.get("cursor"),
                    "matched": False,
                    "reason": "observation_deadline",
                }
            output.append(result.get("new_output", ""))
            request["cursor"] = result.get("next_cursor")
            if (
                result["status"] in {"matched", "exited", "unknown", "unavailable"}
                or datetime.now(UTC) >= deadline
            ):
                return {
                    **result,
                    "job_id": arguments["job_id"],
                    "new_output": "".join(output),
                    "waited_seconds": monotonic() - started,
                }
            if monotonic() >= next_progress:
                await context.report_progress(
                    ToolProgress(
                        completed=int(monotonic() - started),
                        unit="seconds",
                        message="Observing registered task; no business completion inferred.",
                    )
                )
                next_progress = monotonic() + 5
            await asyncio.sleep(min(0.2, max(0, (deadline - datetime.now(UTC)).total_seconds())))


class TerminalWaitTool:
    def __init__(self, jobs: ManagedTerminalJobs) -> None:
        self._jobs = jobs

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="terminal_wait",
            description=(
                "Observe a job_id registered by terminal_start in this run's "
                "assigned environment. Cancellation stops observation, not the job. Timeout "
                "alone does not prove liveness. Cursor is replayable and bound to log identity; "
                "changed/truncated logs return unknown. Regex has a 256-character input limit, "
                "50ms compute limit and 4096-byte overlap across read boundaries. "
                "Exit facts are returned even for pattern-only waits."
            ),
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "job_id": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
                    "max_wait_seconds": {"type": "number", "exclusiveMinimum": 0, "maximum": 590},
                    "cursor": {"type": "string", "maxLength": 256},
                    "until_pattern": {"type": "string", "minLength": 1, "maxLength": 256},
                    "until_exit": {"type": "boolean", "default": True},
                },
                "required": ["job_id", "max_wait_seconds"],
            },
            repetition_observation="expected_wait",
            idempotency=ToolIdempotency.INTRINSIC,
            resource_scopes=["terminal:assigned_environment"],
            timeout_seconds=600,
            max_result_bytes=1_000_000,
        )

    def validate_arguments(self, arguments: dict[str, Any]) -> None:
        if not arguments.get("until_exit", True) and not arguments.get("until_pattern"):
            raise ValueError("Specify an exit or pattern condition.")
        if arguments.get("until_pattern"):
            re.compile(arguments["until_pattern"])

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await self._jobs.wait(arguments, context)


class TerminalStartTool:
    def __init__(self, jobs: ManagedTerminalJobs) -> None:
        self._jobs = jobs

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="terminal_start",
            version="1",
            description=(
                "Start a managed background bash command in the assigned environment. "
                "Returns a run-scoped job_id, replayable log cursor and observed status. "
                "Use terminal_wait to observe it without restarting the command."
            ),
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "command": {"type": "string", "minLength": 1},
                    "cwd": {"type": "string", "pattern": "^/"},
                },
                "required": ["command"],
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            side_effect_type=ToolSideEffect.PROCESS,
            idempotency=ToolIdempotency.KEYED,
            resource_scopes=["terminal:assigned_environment"],
            timeout_seconds=30,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await self._jobs.start(arguments, context)


def managed_terminal_tools(execute: TerminalExecutor) -> list[Any]:
    jobs = ManagedTerminalJobs(execute)
    return [
        RemoteTerminalTool(execute, managed_jobs_available=True),
        TerminalStartTool(jobs),
        TerminalWaitTool(jobs),
    ]
