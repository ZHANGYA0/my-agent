"""Run one minimal real Provider request without printing model content or credentials."""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Literal, cast

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.domain.models import ConversationItem, ModelRequest, ToolSpec

type ProviderName = Literal["openai", "deepseek", "anthropic"]


async def verify(provider_name: str, *, require_tool: bool) -> None:
    settings = Settings(provider=cast(ProviderName, provider_name))
    provider = build_provider(settings)
    prompt = "Use the echo tool with text hello." if require_tool else "Reply with OK."
    tools = (
        [
            ToolSpec(
                name="echo",
                description="Return the provided text unchanged.",
                input_schema={
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                    "additionalProperties": False,
                },
            )
        ]
        if require_tool
        else []
    )
    response = await provider.generate(
        ModelRequest(
            model=settings.resolved_model,
            instructions=(
                "Use the requested tool and do not answer directly."
                if require_tool
                else "Return a short acknowledgement."
            ),
            items=[ConversationItem.message("user", prompt)],
            tools=tools,
            max_output_tokens=128 if require_tool else 32,
        )
    )
    print(
        json.dumps(
            {
                "provider": provider.name,
                "model": settings.resolved_model,
                "has_output": bool(response.final_text or response.tool_calls),
                "has_tool_call": bool(response.tool_calls),
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
                "total_tokens": response.usage.total_tokens,
            }
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("provider", choices=["openai", "deepseek", "anthropic"])
    parser.add_argument("--require-tool", action="store_true")
    args = parser.parse_args()
    asyncio.run(verify(args.provider, require_tool=args.require_tool))


if __name__ == "__main__":
    main()
