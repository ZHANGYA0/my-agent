"""Replay a failed conversation-summary request and record provider finish metadata.

This reads an existing event database without modifying it. It intentionally
records no conversation text or API credential in the output report.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any, cast
from uuid import UUID

from openai import AsyncOpenAI

from my_agent.context.compactor import ContextSummary, LLMContextCompactor
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import ModelInputItem
from my_agent.models.providers.deepseek import DEEPSEEK_BASE_URL, DEEPSEEK_DEFAULT_MODEL
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.runtime.loop import (
    _flatten_history_items,
    _history_items_by_message,
)
from my_agent.runtime.reducer import reduce_conversation
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore


async def _failed_source(database: Path) -> tuple[list[ModelInputItem], AgentEvent]:
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{database.as_posix()}")
    try:
        all_events = await store.load_all()
    finally:
        await store.close()
    failure = next(
        (
            event
            for event in reversed(all_events)
            if event.type == EventType.CONTEXT_COMPACTION_FAILED
            and event.payload.get("scope") == "conversation"
            and "returned no text" in str(event.payload.get("error", ""))
        ),
        None,
    )
    if failure is None:
        raise ValueError("No failed empty-text conversation compaction was found.")
    conversation_events = [
        event
        for event in all_events
        if event.resolved_conversation_id == failure.resolved_conversation_id
    ]
    projection = reduce_conversation(
        conversation_events, conversation_id=failure.resolved_conversation_id
    )
    source = cast(dict[str, Any], failure.payload["source"])
    previous_id = UUID(str(source["previous_summary_event_id"]))
    previous_event = next(event for event in conversation_events if event.id == previous_id)
    previous = ModelInputItem.model_validate(previous_event.payload["replacement"])
    message_by_id = {message.event_id: message for message in projection.messages}
    raw_messages = [
        message_by_id[UUID(str(value))]
        for value in cast(list[Any], source["new_message_event_ids"])
    ]
    grouped = _history_items_by_message(conversation_events, raw_messages)
    return [previous, *_flatten_history_items(grouped, raw_messages)], failure


async def diagnose(
    database: Path, output_directory: Path, *, no_reasoning_only: bool = False
) -> None:
    items, failure = await _failed_source(database)
    api_key = os.environ.get("MY_AGENT_DEEPSEEK_API_KEY")
    if not api_key:
        raise ValueError("MY_AGENT_DEEPSEEK_API_KEY is required in the process environment.")
    rendered_input = [OpenAIResponsesProvider._to_openai_item(item) for item in items]
    source_hash = hashlib.sha256(
        json.dumps(rendered_input, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    attempts: list[dict[str, Any]] = []
    variants = (
        [(2_048, "none")] * 3
        if no_reasoning_only
        else [(2_048, None), (2_048, None), (4_096, None)]
    )
    async with AsyncOpenAI(api_key=api_key, base_url=DEEPSEEK_BASE_URL) as client:
        for max_output_tokens, reasoning_effort in variants:
            started = perf_counter()
            if reasoning_effort == "none":
                response = await client.responses.create(
                    model=DEEPSEEK_DEFAULT_MODEL,
                    instructions=LLMContextCompactor.PROMPT,
                    input=cast(Any, rendered_input),
                    tools=[],
                    parallel_tool_calls=True,
                    max_output_tokens=max_output_tokens,
                    store=False,
                    text={"format": {"type": "json_object"}},
                    reasoning={"effort": "none"},
                )
            else:
                response = await client.responses.create(
                    model=DEEPSEEK_DEFAULT_MODEL,
                    instructions=LLMContextCompactor.PROMPT,
                    input=cast(Any, rendered_input),
                    tools=[],
                    parallel_tool_calls=True,
                    max_output_tokens=max_output_tokens,
                    store=False,
                    text={"format": {"type": "json_object"}},
                )
            raw = response.model_dump()
            output_items = cast(list[dict[str, Any]], raw.get("output") or [])
            usage = cast(dict[str, Any], raw.get("usage") or {})
            summary_valid = False
            if response.output_text:
                try:
                    ContextSummary.model_validate(json.loads(response.output_text))
                    summary_valid = True
                except (TypeError, ValueError):
                    pass
            attempts.append(
                {
                    "max_output_tokens": max_output_tokens,
                    "reasoning_effort": reasoning_effort,
                    "status": raw.get("status"),
                    "incomplete_details": raw.get("incomplete_details"),
                    "output_text_chars": len(response.output_text or ""),
                    "output_item_types": [item.get("type") for item in output_items],
                    "output_item_statuses": [item.get("status") for item in output_items],
                    "usage": usage,
                    "summary_valid": summary_valid,
                    "marker_retained": "CONTEXT-V2-MARKER-741" in (response.output_text or ""),
                    "elapsed_seconds": perf_counter() - started,
                }
            )
    report = {
        "verified_at": datetime.now(UTC).isoformat(),
        "source_database": str(database),
        "failed_event_id": str(failure.id),
        "source_item_count": len(items),
        "source_item_kinds": [item.kind for item in items],
        "source_sha256": source_hash,
        "model": DEEPSEEK_DEFAULT_MODEL,
        "no_reasoning_only": no_reasoning_only,
        "attempts": attempts,
    }
    await asyncio.to_thread(output_directory.mkdir, parents=True, exist_ok=False)
    await asyncio.to_thread(
        (output_directory / "report.json").write_text,
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--no-reasoning-only", action="store_true")
    arguments = parser.parse_args()
    asyncio.run(
        diagnose(
            arguments.database.resolve(),
            arguments.output_directory.resolve(),
            no_reasoning_only=arguments.no_reasoning_only,
        )
    )


if __name__ == "__main__":
    main()
