"""Small live DeepSeek check that forces a real incremental context summary.

Requires MY_AGENT_DEEPSEEK_API_KEY in the process environment. Writes only the
event database and a compact metrics report to a new output directory.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from time import perf_counter

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.context.evaluation import measure_context_run
from my_agent.domain.events import EventType

MARKER = "CONTEXT-V2-MARKER-741"
CONTEXT_WINDOW = 16_384
ROUNDS = 6


async def run(output_directory: Path, *, max_output_tokens: int = 4_096) -> bool:
    database = (output_directory / "events.db").resolve()
    settings = Settings(
        provider="deepseek",
        workspace=output_directory / "workspace",
        database_url=f"sqlite+aiosqlite:///{database.as_posix()}",
        model_context_window_tokens=CONTEXT_WINDOW,
        max_output_tokens_per_call=max_output_tokens,
        max_turns=4,
        compaction_enabled=True,
    )
    container = await build_container(settings)
    run_metrics: list[dict[str, object]] = []
    conversation_id = None
    try:
        for index in range(1, ROUNDS + 1):
            # Each message fits alone, but all six rounds cannot fit in 16K.
            note = f"Background item {index}: " + ("Routine context detail. " * 300)
            prompt = (
                f"Keep this user constraint active: include {MARKER} in every answer. "
                f"Acknowledge round {index} briefly. {note}"
            )
            started = perf_counter()
            if conversation_id is None:
                view = await container.service.start(
                    prompt,
                    model=settings.resolved_model,
                    instructions="Follow the user's still-active constraints. Reply briefly.",
                )
                conversation_id = view.state.conversation_id
                if conversation_id is None:
                    raise RuntimeError("No conversation id was created.")
            else:
                view = await container.service.follow_up(
                    conversation_id,
                    prompt,
                    model=settings.resolved_model,
                    instructions="Follow the user's still-active constraints. Reply briefly.",
                )
            metrics = measure_context_run(
                view.events,
                task_succeeded=(
                    view.state.status.value == "completed" and MARKER in (view.state.output or "")
                ),
                elapsed_seconds=perf_counter() - started,
            )
            run_metrics.append(
                {
                    "round": index,
                    "status": view.state.status.value,
                    "error": view.state.error,
                    **metrics.model_dump(),
                }
            )
            if view.state.status.value != "completed":
                break
        assert conversation_id is not None
        conversation_events = await container.event_store.load_conversation(conversation_id)
        summaries = sum(
            event.type == EventType.CONVERSATION_CONTEXT_COMPACTED for event in conversation_events
        )
        windows = [
            (
                int(event.payload["estimated_input_tokens"]),
                int(event.payload["threshold_tokens"]),
            )
            for event in conversation_events
            if event.type == EventType.CONTEXT_WINDOW_SELECTED
        ]
        report: dict[str, object] = {
            "provider": "deepseek",
            "model": settings.resolved_model,
            "configured_context_window_tokens": CONTEXT_WINDOW,
            "configured_max_output_tokens_per_call": max_output_tokens,
            "configured_compaction_max_output_tokens": settings.compaction_max_output_tokens,
            "rounds": run_metrics,
            "conversation_summary_count": summaries,
            "window_prechecks": len(windows),
            "all_window_prechecks_within_budget": all(
                estimated <= threshold for estimated, threshold in windows
            ),
            "context_failures": [
                {"type": event.type.value, "payload": event.payload}
                for event in conversation_events
                if event.type
                in {
                    EventType.CONTEXT_COMPACTION_FAILED,
                    EventType.RUN_BUDGET_EXHAUSTED,
                }
            ],
            "passed": len(run_metrics) == ROUNDS
            and all(bool(item["task_succeeded"]) for item in run_metrics)
            and summaries >= 1
            and len(windows) >= ROUNDS
            and all(estimated <= threshold for estimated, threshold in windows),
        }
        (output_directory / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        return bool(report["passed"])
    finally:
        await container.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--max-output-tokens", type=int, default=4_096)
    arguments = parser.parse_args()
    if arguments.max_output_tokens < 1 or arguments.max_output_tokens >= CONTEXT_WINDOW:
        parser.error("--max-output-tokens must be between 1 and the context window")
    output_directory = arguments.output_directory.resolve()
    output_directory.mkdir(parents=True, exist_ok=False)
    raise SystemExit(
        0
        if asyncio.run(run(output_directory, max_output_tokens=arguments.max_output_tokens))
        else 1
    )


if __name__ == "__main__":
    main()
