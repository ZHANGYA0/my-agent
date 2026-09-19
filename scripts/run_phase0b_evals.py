"""运行 Phase 0B 的 30 条确定性任务并导出可复现记录."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import cast

from my_agent.application.service import AgentService, RunView
from my_agent.context.builder import DefaultContextBuilder
from my_agent.evals.models import DeterministicEvalCase
from my_agent.evals.runner import DeterministicEvalRunner, records_to_ndjson, summarize_records
from my_agent.models.providers.demo import DemoProvider
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


def load_cases(project_root: Path) -> list[DeterministicEvalCase]:
    dataset = project_root / "tests" / "evals" / "phase0b_deterministic_cases.json"
    values: object = json.loads(dataset.read_text(encoding="utf-8"))
    if not isinstance(values, list):
        raise ValueError("Phase 0B dataset must be a JSON list.")
    return [DeterministicEvalCase.model_validate(value) for value in cast(list[object], values)]


async def run(project_root: Path, output_directory: Path) -> None:
    store = InMemoryEventStore()
    registry = ToolRegistry([EchoTool()])
    runtime = AgentLoop(
        provider=DemoProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=output_directory, max_turns=5),
    )
    service = AgentService(runtime, store)

    async def execute(user_input: str) -> RunView:
        return await service.start(
            user_input,
            model="demo",
            instructions="deterministic eval",
        )

    runner = DeterministicEvalRunner(
        execute,
        runtime_snapshot={
            "runtime": "my-agent",
            "provider": "demo",
            "model": "demo",
            "suite": "phase0b-deterministic-v1",
        },
    )
    try:
        records = await runner.run_all(load_cases(project_root))
    finally:
        await store.close()

    summary = summarize_records(records)
    summary_json = summary.model_dump_json(indent=2)
    write_results(output_directory, records_to_ndjson(records), summary_json)
    print(summary_json)


def write_results(output_directory: Path, records: str, summary: str) -> None:
    (output_directory / "records.ndjson").write_text(records + "\n", encoding="utf-8")
    (output_directory / "summary.json").write_text(summary + "\n", encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output-directory",
        type=Path,
        default=Path("workspace/phase0b-eval"),
    )
    return parser.parse_args()


def main() -> None:
    arguments = parse_args()
    project_root = Path(__file__).resolve().parents[1]
    output_directory: Path = arguments.output_directory.resolve()
    output_directory.mkdir(parents=True, exist_ok=True)
    asyncio.run(run(project_root, output_directory))


if __name__ == "__main__":
    main()
