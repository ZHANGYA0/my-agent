"""Run one minimal real Provider request without printing model content or credentials."""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Literal, cast

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.domain.models import ModelInputItem, ModelRequest, ModelResponse, ToolSpec
from my_agent.models.protocol import StreamingModelProvider

type ProviderName = Literal["openai", "deepseek", "volcengine", "anthropic"]


async def verify(
    provider_name: str,
    *,
    model: str | None,
    require_tool: bool,
    streaming: bool = False,
) -> None:
    settings = Settings(provider=cast(ProviderName, provider_name), model=model)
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
    request = ModelRequest(
        model=settings.resolved_model,
        instructions=(
            "Use the requested tool and do not answer directly."
            if require_tool
            else "Return a short acknowledgement."
        ),
        items=[ModelInputItem.message("user", prompt)],
        tools=tools,
        max_output_tokens=(2_048 if require_tool else 1_024)
        if provider_name == "volcengine"
        else (128 if require_tool else 32),
    )
    delta_count = 0
    response: ModelResponse | None
    if streaming:
        if not isinstance(provider, StreamingModelProvider):
            raise RuntimeError(f"{provider.name} does not implement streaming")
        response = None
        async for event in provider.stream(request):
            if event.type == "text_delta":
                delta_count += 1
            if event.type == "completed":
                response = event.response
        if response is None:
            raise RuntimeError("Provider stream ended without a completed response")
    else:
        response = await provider.generate(request)
    print(
        json.dumps(
            {
                "provider": provider.name,
                "model": settings.resolved_model,
                "streaming": streaming,
                "text_deltas": delta_count,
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
    parser.add_argument(
        "provider", choices=["openai", "deepseek", "volcengine", "anthropic"]
    )
    parser.add_argument("--model")
    parser.add_argument("--require-tool", action="store_true")
    parser.add_argument("--stream", action="store_true")
    args = parser.parse_args()
    asyncio.run(
        verify(
            args.provider,
            model=args.model,
            require_tool=args.require_tool,
            streaming=args.stream,
        )
    )


if __name__ == "__main__":
    main()
