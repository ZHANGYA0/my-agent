"""OpenAI Agents SDK baseline. Install with: uv sync --extra baseline"""

from __future__ import annotations

import asyncio
import sys

from agents import Agent, Runner, function_tool


@function_tool
def echo(text: str) -> str:
    """Return text unchanged."""
    return text


async def main(prompt: str) -> None:
    agent = Agent(
        name="baseline-agent",
        instructions="Solve the task carefully and use tools when useful.",
        tools=[echo],
    )
    result = await Runner.run(agent, prompt)
    print(result.final_output)


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or "Say hello."))
