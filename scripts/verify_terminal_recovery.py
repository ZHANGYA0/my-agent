"""Exercise the production loop's no-tools recovery on a saved terminal context.

This reuses gathered evidence and is not a fresh autonomous benchmark pass.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from arkruntime import AsyncArk  # pyright: ignore[reportMissingTypeStubs]

from my_agent.domain.events import AgentEvent
from my_agent.domain.models import ModelInputItem, ModelRequest, RunState, ToolSpec
from my_agent.models.providers.volcengine import (
    VOLCENGINE_AGENT_PLAN_BASE_URL,
    VolcengineResponsesProvider,
)
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry
from scripts.replay_volcengine_terminal import _last_request  # pyright: ignore[reportPrivateUsage]


class SavedTerminalContext:
    def __init__(self, request: ModelRequest) -> None:
        self.request = request

    def build(self, state: RunState, tools: list[ToolSpec]) -> ModelRequest:
        del state, tools
        return self.request


async def run(args: argparse.Namespace) -> None:
    source = args.events.resolve()
    sequence, payload = _last_request(source)
    snapshot: dict[str, Any] = payload["request"]
    if snapshot["tool_choice"] != "none":
        raise ValueError("Only a saved no-tools terminal request may be replayed.")
    request = ModelRequest(
        model=str(payload["model"]),
        instructions=snapshot["instructions"],
        items=[ModelInputItem.model_validate(item) for item in snapshot["items"]],
        tools=[],
        tool_choice="none",
        max_output_tokens=payload["max_output_tokens"],
        reasoning_effort=payload.get("reasoning_effort"),
    )
    original = next(
        item.content for item in request.items if item.kind == "message" and item.role == "user"
    )
    directory = args.output_directory.resolve()
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=False)
    script_path = await asyncio.to_thread(Path(__file__).resolve)
    plan = {
        "diagnostic_only": True,
        "autonomous_benchmark_pass": False,
        "source_events_sha256": hashlib.sha256(
            await asyncio.to_thread(source.read_bytes)
        ).hexdigest(),
        "source_sequence": sequence,
        "request": request.model_dump(mode="json"),
        "runtime_source_sha256": hashlib.sha256(
            await asyncio.to_thread(
                (script_path.parents[1] / "src/my_agent/runtime/loop.py").read_bytes
            )
        ).hexdigest(),
    }
    await asyncio.to_thread(
        (directory / "plan.json").write_text,
        json.dumps(plan, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    client = AsyncArk(
        api_key=os.environ["MY_AGENT_VOLCENGINE_API_KEY"],
        base_url=VOLCENGINE_AGENT_PLAN_BASE_URL,
        max_retries=0,
    )
    registry = ToolRegistry([])
    loop = AgentLoop(
        provider=VolcengineResponsesProvider("unused", client=client),
        context_builder=SavedTerminalContext(request),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(
            workspace=directory,
            max_turns=4,
            max_wall_time_seconds=120,
            max_output_tokens_per_call=request.max_output_tokens,
            context_management_v2=False,
            compaction_threshold_tokens=None,
        ),
    )
    try:
        events: list[AgentEvent] = []
        async for event in loop.start(
            original or "", model=request.model, instructions=request.instructions
        ):
            events.append(event)
            await asyncio.to_thread(
                (directory / "events.json").write_text,
                json.dumps(
                    [e.model_dump(mode="json") for e in events], ensure_ascii=False, indent=2
                ),
                encoding="utf-8",
            )
        state = reduce_run(events)
        result: dict[str, Any] = {
            "status": state.status.value,
            "output": state.output,
            "usage": state.usage.model_dump(mode="json"),
            "recoveries": [
                e.payload
                for e in events
                if e.type.value == "model.started" and e.payload.get("recovery")
            ],
            "tool_executions": sum(e.type.value == "tool.started" for e in events),
        }
        await asyncio.to_thread(
            (directory / "result.json").write_text,
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(json.dumps({k: v for k, v in result.items() if k not in {"output", "recoveries"}}))
    finally:
        await client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
