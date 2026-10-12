"""Probe Agent Plan streaming with the official Ark SDK without logging content."""

from __future__ import annotations

import asyncio
import json
import os
from collections import Counter
from typing import Any

from arkruntime import AsyncArk  # pyright: ignore[reportMissingTypeStubs]

BASE_URL = "https://ark.cn-beijing.volces.com/api/plan/v3"
MODEL = "deepseek-v4.1-flash"


async def probe(*, with_tool: bool) -> dict[str, Any]:
    key = os.environ.get("MY_AGENT_VOLCENGINE_API_KEY")
    if not key:
        raise RuntimeError("MY_AGENT_VOLCENGINE_API_KEY is not available")
    client: Any = AsyncArk(base_url=BASE_URL, api_key=key)
    options: dict[str, Any] = {
        "model": MODEL,
        "input": (
            "Call echo with text hello. Do not answer directly."
            if with_tool
            else "Reply with OK."
        ),
        "max_output_tokens": 2048,
        "store": False,
        "stream": True,
    }
    if with_tool:
        options["tools"] = [
            {
                "type": "function",
                "name": "echo",
                "description": "Return the provided text unchanged.",
                "parameters": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                    "additionalProperties": False,
                },
                "strict": False,
            }
        ]
        options["tool_choice"] = "required"

    event_types: Counter[str] = Counter()
    added_argument_types: list[str] = []
    completed: Any = None
    try:
        stream: Any = await client.responses.create(**options)
        async for event in stream:
            event_type = getattr(event, "type", "unknown")
            event_types[event_type] += 1
            if event_type == "response.output_item.added":
                item = getattr(event, "item", None)
                if getattr(item, "type", None) == "function_call":
                    added_argument_types.append(type(getattr(item, "arguments", None)).__name__)
            if event_type == "response.completed":
                completed = event.response
    finally:
        await client.close()

    output: list[Any] = getattr(completed, "output", None) or []
    tool_calls = [item for item in output if getattr(item, "type", None) == "function_call"]
    usage = getattr(completed, "usage", None)
    return {
        "mode": "tool" if with_tool else "text",
        "events": dict(event_types),
        "initial_tool_arguments_types": added_argument_types,
        "completed": completed is not None,
        "status": getattr(completed, "status", None),
        "tool_count": len(tool_calls),
        "tool_arguments_types": [
            type(getattr(item, "arguments", None)).__name__ for item in tool_calls
        ],
        "input_tokens": getattr(usage, "input_tokens", None),
        "output_tokens": getattr(usage, "output_tokens", None),
    }


async def main() -> None:
    for with_tool in (False, True):
        print(json.dumps(await probe(with_tool=with_tool), ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
