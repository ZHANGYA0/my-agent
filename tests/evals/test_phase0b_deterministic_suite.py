from __future__ import annotations

import json
from pathlib import Path

import pytest

from my_agent.application.service import AgentService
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


def build_runner(tmp_path: Path) -> DeterministicEvalRunner:
    store = InMemoryEventStore()
    registry = ToolRegistry([EchoTool()])
    runtime = AgentLoop(
        provider=DemoProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_turns=5),
    )
    service = AgentService(runtime, store)

    async def execute(user_input: str):  # type: ignore[no-untyped-def]
        return await service.start(user_input, model="demo", instructions="deterministic eval")

    return DeterministicEvalRunner(
        execute,
        runtime_snapshot={
            "runtime": "my-agent",
            "provider": "demo",
            "model": "demo",
            "suite": "phase0b-deterministic-v1",
        },
    )


def load_cases() -> list[DeterministicEvalCase]:
    path = Path(__file__).with_name("phase0b_deterministic_cases.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [DeterministicEvalCase.model_validate(item) for item in raw]


@pytest.mark.asyncio
async def test_thirty_deterministic_cases_produce_versioned_records(tmp_path: Path) -> None:
    cases = load_cases()
    records = await build_runner(tmp_path).run_all(cases)

    assert len(cases) == 30
    assert len(records) == 30
    assert all(record.grader_passed for record in records)
    assert all(record.schema_version == 1 for record in records)
    assert all(record.trajectory for record in records)
    assert len({record.task_id for record in records}) == 30
    assert len({record.attempt_id for record in records}) == 30

    exported = [json.loads(line) for line in records_to_ndjson(records).splitlines()]
    assert len(exported) == 30
    assert exported[0]["runtime_snapshot"]["suite"] == "phase0b-deterministic-v1"

    summary = summarize_records(records)
    assert summary.attempts == 30
    assert summary.passed == 30
    assert summary.pass_rate == 1
    assert summary.status_counts == {"completed": 30}


@pytest.mark.asyncio
async def test_retry_keeps_task_identity_and_creates_new_attempt(tmp_path: Path) -> None:
    case = load_cases()[0]
    runner = build_runner(tmp_path)

    first = await runner.run(case)
    retry = await runner.run(case)

    assert retry.task_id == first.task_id
    assert retry.task_version == first.task_version
    assert retry.attempt_id != first.attempt_id
    assert retry.run_id != first.run_id
