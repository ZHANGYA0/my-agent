"""Run the credential-free 30-case Phase 1 CI quality gate."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import cast

from my_agent.application.service import AgentService, RunView
from my_agent.context.builder import DefaultContextBuilder
from my_agent.evals.gate import attempt_from_record
from my_agent.evals.models import (
    DeterministicEvalCase,
    EvalDatasetKind,
    QualityGatePolicy,
    migrate_deterministic_cases,
)
from my_agent.evals.repository import EventBackedEvalRepository
from my_agent.evals.runner import DeterministicEvalRunner
from my_agent.models.providers.demo import DemoProvider
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


async def run(project_root: Path) -> bool:
    cases = _load_cases(project_root / "tests/evals/phase0b_deterministic_cases.json")
    dataset = migrate_deterministic_cases(
        cases,
        dataset_id="phase1-ci-regression",
        dataset_version=1,
        name="Phase 1 credential-free regression",
        kind=EvalDatasetKind.REGRESSION,
    )
    store = InMemoryEventStore()
    repository = EventBackedEvalRepository(store)
    eval_run = await repository.start_run(
        dataset,
        runtime_snapshot={
            "runtime": "my-agent",
            "provider": "demo",
            "model": "demo",
            "dataset": dataset.dataset_id,
            "dataset_sha256": dataset.digest,
        },
    )
    registry = ToolRegistry([EchoTool()])
    runtime = AgentLoop(
        provider=DemoProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=project_root, max_turns=5),
    )
    service = AgentService(runtime, store)

    async def execute(user_input: str) -> RunView:
        return await service.start(user_input, model="demo", instructions="deterministic eval")

    runner = DeterministicEvalRunner(
        execute,
        runtime_snapshot={
            "runtime": "my-agent",
            "provider": "demo",
            "model": "demo",
            "dataset": dataset.dataset_id,
            "dataset_sha256": dataset.digest,
        },
    )
    try:
        for record in await runner.run_all(cases):
            await repository.record_attempt(
                attempt_from_record(record, eval_run_id=eval_run.eval_run_id)
            )
        completed = await repository.complete_run(
            eval_run.eval_run_id,
            QualityGatePolicy(),
        )
        assert completed.gate is not None
        print(completed.gate.model_dump_json(indent=2))
        return completed.gate.passed
    finally:
        await store.close()


def _load_cases(path: Path) -> list[DeterministicEvalCase]:
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Deterministic Dataset must be a JSON list.")
    return [DeterministicEvalCase.model_validate(item) for item in cast(list[object], raw)]


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    raise SystemExit(0 if asyncio.run(run(project_root)) else 1)


if __name__ == "__main__":
    main()
