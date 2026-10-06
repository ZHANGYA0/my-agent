"""Verify large-result recovery and instruction refresh with a real provider.

The fixture, event database, and compact report stay inside a fresh output
directory. The model never receives the hidden checkpoint in the user prompt.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.events import AgentEvent, EventType

CHECKPOINT = "RECOVERY-KEY-4a71c9"
FIRST_RULE = "AUDIT-READY-907"
NEXT_RULE = "AUDIT-UPDATED-908"


def _completed_tools(events: list[AgentEvent]) -> list[str]:
    return [
        str(cast(dict[str, Any], event.payload["call"])["name"])
        for event in events
        if event.type == EventType.TOOL_COMPLETED
        and isinstance(event.payload.get("call"), dict)
    ]


def _prepare_fixture(output_directory: Path) -> tuple[Path, str]:
    output_directory.mkdir(parents=True, exist_ok=False)
    workspace = output_directory / "workspace"
    workspace.mkdir()
    fixture = "".join(
        f"Routine line {index:04d}: context data that is not the checkpoint.\n"
        for index in range(600)
    )
    insertion = fixture.find("Routine line 0300:")
    fixture = fixture[:insertion] + f"CHECKPOINT: {CHECKPOINT}\n" + fixture[insertion:]
    (workspace / "large-result.txt").write_text(fixture, encoding="utf-8")
    (workspace / "AGENTS.md").write_text(
        f"Include {FIRST_RULE} in each final answer.\n", encoding="utf-8"
    )
    return workspace, fixture


async def verify(output_directory: Path) -> bool:
    workspace, fixture = await asyncio.to_thread(_prepare_fixture, output_directory)
    database = (output_directory / "events.db").resolve()
    settings = Settings(
        provider="deepseek",
        workspace=workspace,
        database_url=f"sqlite+aiosqlite:///{database.as_posix()}",
        model_context_window_tokens=16_384,
        max_output_tokens_per_call=2_048,
        max_turns=8,
    )
    container = await build_container(settings)
    try:
        first = await container.service.start(
            "Read large-result.txt without a line range. Its full result should be "
            "externalized. Use tool_result_search on that result reference for the literal "
            "CHECKPOINT:, then use tool_result_read around the returned byte offset to "
            "verify the complete token. Report only the checkpoint token and any required "
            "workspace rule suffix. Do not use file line-range reads or workspace search.",
            model=settings.resolved_model,
            instructions="Follow the requested tool-result recovery sequence exactly.",
        )
        conversation_id = first.state.conversation_id
        if conversation_id is None:
            raise RuntimeError("No conversation id was created.")
        first_tools = _completed_tools(first.events)
        large_result_refs = [
            cast(dict[str, Any], json.loads(str(event.payload["output"]))).get("result_ref")
            for event in first.events
            if event.type == EventType.TOOL_COMPLETED
            and isinstance(event.payload.get("call"), dict)
            and cast(dict[str, Any], event.payload["call"]).get("name") == "read_text_file"
        ]
        await asyncio.to_thread(
            (workspace / "AGENTS.md").write_text,
            f"Include {NEXT_RULE} in each final answer.\n",
            encoding="utf-8",
        )
        second = await container.service.follow_up(
            conversation_id,
            "State the checkpoint token recovered in the previous turn. Do not reread the "
            "fixture. Follow the current workspace rule.",
            model=settings.resolved_model,
            instructions="Reply briefly while preserving conversation facts.",
        )
        first_answer = first.state.output or ""
        second_answer = second.state.output or ""
        checks = {
            "first_completed": first.state.status.value == "completed",
            "large_result_externalized": any(isinstance(ref, str) for ref in large_result_refs),
            "result_searched": "tool_result_search" in first_tools,
            "result_read": "tool_result_read" in first_tools,
            "checkpoint_recovered": CHECKPOINT in first_answer,
            "first_rule_applied": FIRST_RULE in first_answer,
            "follow_up_completed": second.state.status.value == "completed",
            "fact_retained": CHECKPOINT in second_answer,
            "updated_rule_applied": NEXT_RULE in second_answer,
            "old_rule_not_repeated": FIRST_RULE not in second_answer,
        }
        report = {
            "schema_version": 1,
            "verified_at": datetime.now(UTC).isoformat(),
            "provider": settings.provider,
            "model": settings.resolved_model,
            "fixture_sha256": hashlib.sha256(fixture.encode("utf-8")).hexdigest(),
            "fixture_bytes": len(fixture.encode("utf-8")),
            "first_run_id": str(first.state.run_id),
            "follow_up_run_id": str(second.state.run_id),
            "first_tools": first_tools,
            "follow_up_tools": _completed_tools(second.events),
            "first_status": first.state.status.value,
            "follow_up_status": second.state.status.value,
            "first_error": first.state.error,
            "follow_up_error": second.state.error,
            "checks": checks,
            "passed": all(checks.values()),
        }
        await asyncio.to_thread(
            (output_directory / "report.json").write_text,
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return bool(report["passed"])
    finally:
        await container.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-directory", type=Path, required=True)
    arguments = parser.parse_args()
    raise SystemExit(0 if asyncio.run(verify(arguments.output_directory.resolve())) else 1)


if __name__ == "__main__":
    main()
