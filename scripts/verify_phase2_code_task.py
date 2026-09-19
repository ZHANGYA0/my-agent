"""Verify the Phase 2 code-task loop with a real DeepSeek provider and Git repository."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from httpx import ASGITransport, AsyncClient

from my_agent.apps.api import create_app
from my_agent.composition.settings import Settings
from my_agent.domain.events import EventType

PROJECT_ROOT = Path(__file__).resolve().parents[1]


async def verify(output_directory: Path) -> bool:
    await asyncio.to_thread(output_directory.mkdir, parents=True, exist_ok=False)
    repository = output_directory / "repository"
    initial_head = await asyncio.to_thread(_prepare_repository, repository)
    runtime_directory = output_directory / "runtime"
    await asyncio.to_thread(runtime_directory.mkdir, parents=True)
    settings = Settings(
        provider="deepseek",
        workspace=repository,
        database_url=f"sqlite+aiosqlite:///{(runtime_directory / 'events.db').as_posix()}",
        telemetry_enabled=False,
        max_turns=12,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
            response = await client.post(
                "/v1/runs",
                json={
                    "input": (
                        "Work in the current Git repository. First call list_workspace_files and "
                        "search_workspace_text to locate total. Before editing, call run_command "
                        "with executable python and arguments ['-m','unittest','-q'] and observe "
                        "the failure. Read the relevant files, make the smallest fix with "
                        "write_text_file, "
                        "and rerun the exact unittest command until it passes. Finally call "
                        "inspect_git_changes, review the diff, do not stage or commit, and end "
                        "with "
                        "CODE-FIXED-251."
                    )
                },
                timeout=180,
            )
            response.raise_for_status()
            view, approvals = await _approve_until_terminal(
                client, cast(dict[str, Any], response.json())
            )
            state = cast(dict[str, Any], view["state"])
            events = cast(list[dict[str, Any]], view["events"])
            completed_tools = [
                cast(dict[str, Any], cast(dict[str, Any], event["payload"])["call"])["name"]
                for event in events
                if event["type"] == EventType.TOOL_COMPLETED.value
            ]
            command_outputs = [
                json.loads(str(cast(dict[str, Any], event["payload"])["output"]))
                for event in events
                if event["type"] == EventType.TOOL_COMPLETED.value
                and cast(dict[str, Any], cast(dict[str, Any], event["payload"])["call"])["name"]
                == "run_command"
            ]
            diff_outputs = [
                json.loads(str(cast(dict[str, Any], event["payload"])["output"]))
                for event in events
                if event["type"] == EventType.TOOL_COMPLETED.value
                and cast(dict[str, Any], cast(dict[str, Any], event["payload"])["call"])["name"]
                == "inspect_git_changes"
            ]
            final_source = (repository / "calculator.py").read_text(encoding="utf-8")
            current_head = _git(repository, "rev-parse", "HEAD").strip()
            status = _git(repository, "status", "--porcelain=v1")
            diff = str(diff_outputs[-1].get("diff", "")) if diff_outputs else ""
            checks = {
                "completed": state.get("status") == "completed",
                "answer_passed": "CODE-FIXED-251" in str(state.get("output", "")),
                "repository_browsed": {
                    "list_workspace_files",
                    "search_workspace_text",
                    "read_text_file",
                }.issubset(set(completed_tools)),
                "failure_observed": bool(command_outputs)
                and int(command_outputs[0].get("exit_code", 0)) != 0,
                "tests_passed": len(command_outputs) >= 2
                and int(command_outputs[-1].get("exit_code", 1)) == 0,
                "source_fixed": "return sum(values)\n" in final_source
                and "+ 1" not in final_source,
                "artifact_recorded": any(
                    event["type"] == EventType.ARTIFACT_CREATED.value
                    and cast(dict[str, Any], event["payload"]).get("filename") == "calculator.py"
                    for event in events
                ),
                "diff_reviewed": (
                    bool(diff_outputs)
                    and "-    return sum(values) + 1" in diff
                    and "+    return sum(values)" in diff
                ),
                "no_commit": current_head == initial_head,
                "working_tree_preserved": " M calculator.py" in status,
            }
            result = {
                "schema_version": 1,
                "verified_at": datetime.now(UTC).isoformat(),
                "provider": "deepseek",
                "model": settings.resolved_model,
                "conversation_id": str(state["conversation_id"]),
                "run_id": str(state["run_id"]),
                "approval_count": approvals,
                **checks,
                "passed": all(checks.values()),
            }
            (output_directory / "verification.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(json.dumps(result, ensure_ascii=False))
            return bool(result["passed"])


async def _approve_until_terminal(
    client: AsyncClient, view: dict[str, Any]
) -> tuple[dict[str, Any], int]:
    approvals = 0
    while cast(dict[str, Any], view["state"])["status"] == "paused":
        events = cast(list[dict[str, Any]], view["events"])
        required = next(
            event for event in reversed(events) if event["type"] == "tool.approval_required"
        )
        preview = cast(dict[str, Any], cast(dict[str, Any], required["payload"])["preview"])
        response = await client.post(
            f"/v1/runs/{required['run_id']}/resume",
            json={
                "decision": "approve",
                "action_digest": preview["action_digest"],
                "scope": "once",
            },
            timeout=180,
        )
        response.raise_for_status()
        view = cast(dict[str, Any], response.json())
        approvals += 1
        if approvals > 6:
            raise RuntimeError("Code-task verification exceeded its approval bound.")
    return view, approvals


def _prepare_repository(repository: Path) -> str:
    repository.mkdir(parents=True)
    (repository / ".gitignore").write_text(".my-agent/\n__pycache__/\n", encoding="utf-8")
    (repository / "calculator.py").write_text(
        "def total(values: list[int]) -> int:\n    return sum(values) + 1\n",
        encoding="utf-8",
    )
    (repository / "test_calculator.py").write_text(
        (
            "import unittest\n\n"
            "from calculator import total\n\n\n"
            "class CalculatorTest(unittest.TestCase):\n"
            "    def test_total(self) -> None:\n"
            "        self.assertEqual(total([12, 30]), 42)\n\n"
            "    def test_empty(self) -> None:\n"
            "        self.assertEqual(total([]), 0)\n\n\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n"
        ),
        encoding="utf-8",
    )
    _git(repository, "init")
    _git(repository, "config", "user.email", "phase2@example.invalid")
    _git(repository, "config", "user.name", "Phase 2 Verification")
    _git(repository, "add", ".gitignore", "calculator.py", "test_calculator.py")
    _git(repository, "commit", "-m", "controlled failing fixture")
    return _git(repository, "rev-parse", "HEAD").strip()


def _git(repository: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-directory", type=Path)
    return parser.parse_args()


def main() -> None:
    arguments = parse_args()
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    configured = cast(Path | None, arguments.output_directory)
    output_directory = (
        configured.resolve()
        if configured is not None
        else PROJECT_ROOT / "workspace" / "phase2-code-task" / timestamp
    )
    raise SystemExit(0 if asyncio.run(verify(output_directory)) else 1)


if __name__ == "__main__":
    main()
