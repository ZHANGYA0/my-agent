"""Harbor external adapter; normal my-agent runtime remains in its validated env.

No Harbor dependency is added to my-agent. The host runtime exposes ONLY a
terminal bound here to BaseEnvironment.exec, plus its standard result recovery.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext


def windows_path(path: Path) -> str:
    text = path.resolve().as_posix()
    if not text.startswith("/mnt/") or len(text) < 8 or text[6] != "/":
        raise ValueError("Windows runtime logs must be in a /mnt/<drive>/ directory")
    return text[5].upper() + ":/" + text[7:]


def execution_budget(budget_seconds, started_mono, now_mono):
    """Factual remaining-time upper bound; the external Agent timer is authoritative."""
    if budget_seconds is None:
        return {}
    elapsed = max(0.0, now_mono - started_mono)
    return {
        "agent_limit_seconds": budget_seconds,
        "elapsed_since_adapter_start_seconds": round(elapsed, 3),
        "remaining_agent_seconds_upper_bound": round(max(0.0, budget_seconds - elapsed), 3),
        "budget_clock": (
            "Original external Agent timer remains authoritative; this value never extends it"
        ),
    }


def execution_cpu_quota(task_env_config):
    """Configured task quota only; host logical CPU counts are a different scope."""
    value = getattr(task_env_config, "cpus", None)
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        return {}
    return {
        "cpu_limit_cores": value,
        "source": "Harbor task environment configured CPU quota; not host logical CPU count",
    }


class MyAgent(BaseAgent):
    def __init__(
        self, *args, windows_python: str, runner_path: str, agent_time_budget_seconds=None, **kwargs
    ):
        if agent_time_budget_seconds is not None and (
            type(agent_time_budget_seconds) not in (int, float)
            or not math.isfinite(agent_time_budget_seconds)
            or agent_time_budget_seconds <= 0
        ):
            raise ValueError("Finite positive configured Agent budget required")
        self.agent_time_budget_seconds = agent_time_budget_seconds
        kwargs["skip_model_parsing"] = True
        super().__init__(*args, **kwargs)
        self.windows_python = windows_python
        self.runner_path = runner_path

    @staticmethod
    def name() -> str:
        return "my-agent"

    def version(self) -> str:
        return "0.3.5-harbor-configured-CPU-quota-receipt"

    async def setup(self, environment: BaseEnvironment) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)

    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        budget_started = time.monotonic()
        cpu_quota = execution_cpu_quota(getattr(environment, "task_env_config", None))
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        database = self.logs_dir / "terminal-commands.db"
        with sqlite3.connect(database) as db:
            db.execute("""CREATE TABLE commands (
                rpc_id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT,
                request_json TEXT, result_json TEXT, error_type TEXT)""")
        context.metadata = {
            "adapter": self.version(),
            "native_events": "native/events.db",
            "native_api_capture": "native/api-exchanges",
            "terminal_commands": database.name,
            "provider": "deepseek",
        }
        if cpu_quota:
            context.metadata["execution_resources"] = cpu_quota
        if self.agent_time_budget_seconds is not None:
            context.metadata["execution_budget"] = execution_budget(
                self.agent_time_budget_seconds, budget_started, time.monotonic()
            )
        argv = [
            self.windows_python,
            self.runner_path,
            "--output",
            windows_path(self.logs_dir / "native"),
            "--provider",
            "deepseek",
            "--model",
            self.model_name or "deepseek-v4.1-flash",
        ]
        try:
            inherited_cwd = os.getcwd()
        except FileNotFoundError:
            inherited_cwd = "<deleted or unavailable>"
        stable_cwd = str(Path(self.windows_python).parent)
        (self.logs_dir / "bridge-launch.json").write_text(
            json.dumps(
                {
                    "argv": argv,
                    "started_at": datetime.now(UTC).isoformat(),
                    "task_environment": type(environment).__name__,
                    "credentials_in_container": False,
                    "host_tools_registered": False,
                    "inherited_cwd": inherited_cwd,
                    "explicit_child_cwd": stable_cwd,
                    "interop_present": bool(os.environ.get("WSL_INTEROP")),
                },
                indent=2,
            )
        )
        with (
            (self.logs_dir / "runtime.stderr.txt").open("xb") as stderr,
            (self.logs_dir / "bridge.stdout.jsonl").open("xb") as transcript,
        ):
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=300 * 1024 * 1024,
                cwd=stable_cwd,
            )
            (self.logs_dir / "bridge-process.json").write_text(
                json.dumps(
                    {
                        "pid": process.pid,
                        "status": "started",
                        "argv": argv,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            assert process.stdin is not None and process.stdout is not None

            async def capture_stderr():
                assert process.stderr is not None
                while chunk := await process.stderr.read(65_536):
                    stderr.write(chunk)
                    stderr.flush()

            stderr_pump = asyncio.create_task(capture_stderr())

            async def send(message):
                process.stdin.write((json.dumps(message, ensure_ascii=True) + "\n").encode())
                await process.stdin.drain()

            await send({"type": "start", "instruction": instruction})
            final = None
            try:
                while line := await process.stdout.readline():
                    transcript.write(line)
                    transcript.flush()
                    message = json.loads(line)
                    if message["type"] == "ready":
                        context.metadata["native_process_pid"] = message["pid"]
                        continue
                    if message["type"] == "done":
                        final = message["result"]
                        break
                    if message["type"] == "error":
                        raise RuntimeError("Native runtime failed: " + message["error_type"])
                    if message["type"] != "exec":
                        raise RuntimeError("Unexpected bridge frame")
                    request = message["request"]
                    number = message["id"]
                    if not isinstance(request.get("command"), str) or not request["command"]:
                        raise RuntimeError("Invalid terminal command")
                    timeout = request["timeout_seconds"]
                    if type(timeout) is not int or not 1 <= timeout <= 590:
                        raise RuntimeError("Invalid terminal timeout")
                    cwd = request.get("cwd")
                    if cwd is not None and (not isinstance(cwd, str) or not cwd.startswith("/")):
                        raise RuntimeError("Invalid container cwd")
                    with sqlite3.connect(database) as db:
                        db.execute(
                            "INSERT INTO commands VALUES(?,?,NULL,?,NULL,NULL)",
                            (number, datetime.now(UTC).isoformat(), json.dumps(request)),
                        )
                    try:
                        result = await environment.exec(
                            command=request["command"],
                            cwd=cwd,
                            timeout_sec=timeout,
                        )
                        response = {
                            "stdout": result.stdout or "",
                            "stderr": result.stderr or "",
                            "exit_code": result.return_code,
                            "timed_out": False,
                        }
                    except asyncio.CancelledError:
                        with sqlite3.connect(database) as db:
                            db.execute(
                                "UPDATE commands SET finished_at=?,error_type=? WHERE rpc_id=?",
                                (datetime.now(UTC).isoformat(), "CancelledError", number),
                            )
                        raise
                    except Exception as error:
                        response = {
                            "exit_code": None,
                            "error_type": type(error).__name__,
                            "timed_out": isinstance(error, TimeoutError),
                            "execution_status": "unknown",
                            "guidance": (
                                "Inspect container state before retrying; side effects may remain."
                            ),
                        }
                    if self.agent_time_budget_seconds is not None:
                        response["execution_budget"] = execution_budget(
                            self.agent_time_budget_seconds, budget_started, time.monotonic()
                        )
                    if cpu_quota:
                        response["execution_resources"] = cpu_quota
                    with sqlite3.connect(database) as db:
                        db.execute(
                            "UPDATE commands SET finished_at=?,result_json=? WHERE rpc_id=?",
                            (datetime.now(UTC).isoformat(), json.dumps(response), number),
                        )
                    await send({"type": "result", "id": number, "result": response})
            finally:
                process.stdin.close()
                with contextlib.suppress(BrokenPipeError, ConnectionResetError, TimeoutError):
                    await asyncio.wait_for(process.stdin.wait_closed(), 5)
                try:
                    await asyncio.wait_for(process.wait(), 15)
                except TimeoutError:
                    # Only our bridge process is affected. Never restart Docker,
                    # kill a model server, or claim remote side effects rolled back.
                    process.kill()
                    await process.wait()
                    context.metadata["bridge_cleanup"] = "forced_after_stdin_eof_timeout"
                try:
                    await asyncio.wait_for(stderr_pump, 5)
                except TimeoutError:
                    context.metadata["stderr_capture_incomplete"] = True
                (self.logs_dir / "bridge-exit.json").write_text(
                    json.dumps(
                        {
                            "pid": process.pid,
                            "exit_code": process.returncode,
                            "finished_at": datetime.now(UTC).isoformat(),
                            "done_frame_received": final is not None,
                            "cleanup": context.metadata.get("bridge_cleanup"),
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            if final is None or process.returncode != 0:
                raise RuntimeError(
                    "Native runtime did not complete normally; inspect retained records"
                )
            context.n_input_tokens = final["usage"]["input_tokens"]
            context.n_output_tokens = final["usage"]["output_tokens"]
            context.metadata["native_run_id"] = final["run_id"]
            context.metadata["native_status"] = final["status"]
            with sqlite3.connect(database) as db:
                rows = db.execute(
                    "SELECT rpc_id,request_json,result_json,error_type "
                    "FROM commands ORDER BY rpc_id"
                ).fetchall()
            lines = [
                "# Task execution review",
                "",
                "## Result",
                "",
                "Native status: " + final["status"],
                "",
                "Model: deepseek / " + (self.model_name or "deepseek-v4.1-flash"),
                "",
                str(final.get("output") or final.get("error") or ""),
                "",
                "## Container commands",
                "",
                "| RPC | Command preview | Exit | Error |",
                "| --- | --- | --- | --- |",
            ]
            for number, request_text, response_text, error_type in rows:
                request_data = json.loads(request_text)
                response_data = json.loads(response_text) if response_text else {}
                preview = request_data["command"].replace("\n", " ").replace("|", "\\|")
                if len(preview) > 200:
                    preview = preview[:200] + " … (full command in terminal-commands.db)"
                lines.append(
                    f"| {number} | {preview} | {response_data.get('exit_code')} | "
                    f"{error_type or response_data.get('error_type', '')} |"
                )
            lines.extend(
                [
                    "",
                    "## Evidence",
                    "",
                    "- terminal-commands.db: full commands, outputs, errors and timestamps.",
                    "- bridge.stdout.jsonl / runtime.stderr.txt: original transport.",
                    "- native/events.db and native/events.jsonl: durable runtime events.",
                    "- native/api-exchanges/: redacted real model HTTP/stream records.",
                    "- native/runtime-config.json / native/final.json: config and delivery.",
                    "- ../verifier/: independent Harbor reward and test output.",
                    "",
                    "This report does not replace the verifier reward.",
                ]
            )
            (self.logs_dir / "review.md").write_text("\n".join(lines), encoding="utf-8")
            if final["status"] != "completed":
                raise RuntimeError("Native run ended with status " + final["status"])
