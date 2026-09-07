"""OpenAI Agents SDK paired-eval baseline. Install with the `baseline` extra."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from time import perf_counter
from typing import Any
from uuid import uuid4

from agents import Agent, OpenAIProvider, RunConfig, Runner, RunResult, function_tool

INSTRUCTIONS = "Solve the task carefully and use tools when useful."


@function_tool
def echo(text: str) -> str:
    """Return text unchanged."""

    return text


def normalized_record(
    result: RunResult,
    *,
    task_id: str,
    model: str,
    prompt: str,
    started_at: datetime,
    ended_at: datetime,
    duration_ms: float,
    instructions: str = INSTRUCTIONS,
    max_turns: int = 12,
) -> dict[str, Any]:
    """将 SDK 结果转换成可与自研 Runtime 报告对齐的普通 JSON 数据."""

    input_tokens = sum(response.usage.input_tokens for response in result.raw_responses)
    output_tokens = sum(response.usage.output_tokens for response in result.raw_responses)
    return {
        "schema_version": 1,
        "attempt_id": str(uuid4()),
        "task_id": task_id,
        "task_version": 1,
        "agent_identity": "openai-agents-sdk",
        "runtime_snapshot": {
            "runtime": "openai-agents-sdk",
            "model": model,
            "instructions": instructions,
            "max_turns": str(max_turns),
        },
        "input": prompt,
        "started_at": started_at.isoformat(),
        "ended_at": ended_at.isoformat(),
        "duration_ms": duration_ms,
        "final_status": "completed",
        "final_output": str(result.final_output),
        "trajectory": result.to_input_list(),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "human_interventions": len(result.interruptions),
    }


async def run(
    prompt: str,
    *,
    task_id: str,
    model: str,
    instructions: str = INSTRUCTIONS,
    max_turns: int = 12,
    model_provider: OpenAIProvider | None = None,
    include_echo_tool: bool = True,
) -> dict[str, Any]:
    agent = Agent(
        name="baseline-agent",
        instructions=instructions,
        model=model,
        tools=[echo] if include_echo_tool else [],
    )
    run_config = RunConfig(model_provider=model_provider, tracing_disabled=True)
    started_at = datetime.now(UTC)
    started = perf_counter()
    result = await Runner.run(
        agent,
        prompt,
        max_turns=max_turns,
        run_config=run_config,
    )
    ended_at = datetime.now(UTC)
    return normalized_record(
        result,
        task_id=task_id,
        model=model,
        prompt=prompt,
        started_at=started_at,
        ended_at=ended_at,
        duration_ms=(perf_counter() - started) * 1_000,
        instructions=instructions,
        max_turns=max_turns,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("prompt", nargs="?", default="Say hello.")
    parser.add_argument("--task-id", default="manual-baseline")
    parser.add_argument("--model", default="gpt-5-mini")
    parser.add_argument("--provider", choices=["openai", "deepseek"], default="openai")
    return parser.parse_args()


async def main() -> None:
    args = parse_args()
    model_provider = None
    model = str(args.model)
    if args.provider == "deepseek":
        from my_agent.composition.settings import Settings
        from my_agent.models.providers.deepseek import (
            DEEPSEEK_BASE_URL,
            DEEPSEEK_DEFAULT_MODEL,
        )

        settings = Settings(provider="deepseek")
        if settings.deepseek_api_key is None:
            raise ValueError("MY_AGENT_DEEPSEEK_API_KEY is required")
        if model == "gpt-5-mini":
            model = DEEPSEEK_DEFAULT_MODEL
        model_provider = OpenAIProvider(
            api_key=settings.deepseek_api_key.get_secret_value(),
            base_url=DEEPSEEK_BASE_URL,
            use_responses=True,
        )
    record = await run(
        args.prompt,
        task_id=args.task_id,
        model=model,
        model_provider=model_provider,
    )
    print(json.dumps(record, ensure_ascii=False, default=_json_default))


def _json_default(value: object) -> object:
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


if __name__ == "__main__":
    asyncio.run(main())
