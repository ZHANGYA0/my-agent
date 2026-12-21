"""Per-task workers, with no provider secret or benchmark labels."""

import asyncio
import json
import os
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

root = (
    Path(__file__).resolve().parents[4]
    / "workspace"
    / os.environ.get("PAIRED_RUN", "paired-bench-20261218")
)
prompt = sys.stdin.read()
base = os.environ["BENCH_BASE"]
key = os.environ["BENCH_KEY"]
model = "deepseek-flash"
turns = int(os.getenv("BENCH_TURNS", "6"))
output_cap = int(os.getenv("BENCH_OUTPUT", "8192"))
compact = os.getenv("BENCH_COMPACT") == "1"
window = int(os.getenv("BENCH_WINDOW", "128000"))


async def local():
    from openai import AsyncOpenAI

    from my_agent.application.service import AgentService
    from my_agent.context.builder import DefaultContextBuilder
    from my_agent.context.instructions import InstructionAssembler
    from my_agent.models.providers.deepseek import DeepSeekResponsesProvider
    from my_agent.policy.default import DefaultPolicyEngine
    from my_agent.runtime.loop import AgentLoop, RunOptions
    from my_agent.storage.in_memory_event_store import InMemoryEventStore
    from my_agent.tools.builtin.files import ReadTextFileTool
    from my_agent.tools.executor import DefaultToolExecutor
    from my_agent.tools.registry import ToolRegistry

    store = InMemoryEventStore()
    tools = [ReadTextFileTool()]
    saved = None
    if compact:
        from my_agent.context.compactor import LLMContextCompactor
        from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
        from my_agent.tools.results import LocalToolResultStore

        saved = LocalToolResultStore(Path.cwd().parent / "saved")
        tools.extend([ReadToolResultTool(saved, store), SearchToolResultTool(saved, store)])
    reg = ToolRegistry(tools)
    async with AsyncOpenAI(base_url=base, api_key=key, max_retries=0) as client:
        provider = DeepSeekResponsesProvider(key, client=client)
        rt = AgentLoop(
            provider=provider,
            instruction_assembler=(
                InstructionAssembler(skills_enabled=False)
                if os.getenv("BENCH_CORE") == "1"
                else None
            ),
            context_builder=DefaultContextBuilder(),
            registry=reg,
            executor=DefaultToolExecutor(reg, result_store=saved),
            context_compactor=LLMContextCompactor(
                provider,
                model,
                max_output_tokens=4096,
                max_retry_output_tokens=output_cap,
                reasoning_effort="minimal",
            )
            if compact
            else None,
            policy=DefaultPolicyEngine(),
            event_store=store,
            options=RunOptions(
                workspace=Path.cwd(),
                max_turns=turns,
                max_wall_time_seconds=int(os.getenv("BENCH_SECONDS", "180")),
                max_output_tokens_per_call=output_cap,
                reasoning_effort="high",
                model_context_window_tokens=window,
                model_call_timeout_seconds=170,
            ),
        )
        r = await AgentService(rt, store).start(prompt, model=model, instructions="")
        return dict(
            answer=r.state.output,
            ok=r.state.status.value == "completed",
            error=r.state.error,
            **(
                {
                    "context_events": [
                        e.type.value for e in await store.load_all() if "compact" in e.type.value
                    ],
                    "context_window": window,
                }
                if compact
                else {}
            ),
        )


def hermes():
    sys.path.insert(0, str(root / "hermes"))
    from run_agent import AIAgent
    from tools.toolsets import create_custom_toolset

    create_custom_toolset("bench_read", "Read local text", tools=["read_file"])
    agent = AIAgent(
        base_url=base,
        api_key=key,
        provider="custom",
        api_mode="chat_completions",
        model=model,
        enabled_toolsets=["bench_read"],
        max_iterations=turns,
        max_tokens=output_cap,
        quiet_mode=True,
        reasoning_config={"enabled": True, "effort": "high"},
        cwd=str(Path.cwd()),
        skip_memory=True,
        skip_context_files=True,
        skip_background_review=True,
    )
    r = agent.run_conversation(prompt)
    return dict(
        answer=r.get("final_response"),
        ok=not r.get("failed", False),
        error=r.get("error"),
        **(
            {
                "compressions": agent.context_compressor.compression_count,
                "context_window": agent.context_compressor.context_length,
            }
            if compact
            else {}
        ),
    )


with redirect_stdout(StringIO()):
    result = asyncio.run(local()) if sys.argv[1] == "my-agent" else hermes()
print("BENCH_RESULT=" + json.dumps(result, ensure_ascii=True), flush=True)
