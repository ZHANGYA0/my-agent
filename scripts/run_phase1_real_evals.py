"""Run one event-backed Phase 1 DeepSeek regression and quality gate."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.domain.events import CURRENT_EVENT_SCHEMA_VERSION
from my_agent.evals.gate import attempt_from_record
from my_agent.evals.models import (
    EvalDatasetKind,
    EvalRecord,
    QualityGatePolicy,
    RealEvalCase,
    apply_real_case_overrides,
    migrate_real_cases,
)
from my_agent.evals.real_runner import RealEvalRunner
from my_agent.evals.repository import EventBackedEvalRepository
from my_agent.evals.runner import records_to_ndjson, summarize_records
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore

INSTRUCTIONS = (
    "You are running a deterministic workspace evaluation. Follow the task exactly. "
    "Use read_text_file for every requested source file and write_text_file for every requested "
    "artifact. Use only relative paths. Do not invent source facts. After completing all tool "
    "operations, provide the requested concise final answer or the exact completion marker."
)
PROJECT_ROOT = Path(__file__).resolve().parents[1]


async def run(cases: list[RealEvalCase], output_directory: Path) -> bool:
    settings = Settings(provider="deepseek", model=None)
    provider = ModelGateway(
        build_provider(settings),
        ModelGatewayOptions(
            max_attempts=settings.model_max_attempts,
            timeout_seconds=settings.model_timeout_seconds,
            requests_per_minute=settings.model_requests_per_minute,
        ),
    )
    dataset = migrate_real_cases(
        cases,
        dataset_id="phase1-real-regression",
        dataset_version=2,
        name="Phase 1 real workspace regression",
        kind=EvalDatasetKind.REGRESSION,
        migrated_from="phase0b-real-list-v1+phase1-overrides-v1",
    )
    (output_directory / "dataset-manifest.json").write_text(
        dataset.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    event_database = output_directory / "eval-events.db"
    event_store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{event_database.as_posix()}")
    await event_store.initialize()
    repository = EventBackedEvalRepository(event_store)
    runtime_snapshot = {
        "runtime": "my-agent",
        "runtime_version": "0.2.0",
        "provider": "deepseek",
        "model": settings.resolved_model,
        "dataset": dataset.dataset_id,
        "dataset_sha256": dataset.digest,
        "instructions_version": "phase1-real-v1",
        "git_commit": _git_commit(PROJECT_ROOT),
        "event_schema_version": str(CURRENT_EVENT_SCHEMA_VERSION),
        "database_backend": "sqlite",
    }
    eval_run = await repository.start_run(dataset, runtime_snapshot=runtime_snapshot)
    runner = RealEvalRunner(
        provider,
        model=settings.resolved_model,
        output_root=output_directory / "tasks",
        runtime_snapshot=runtime_snapshot,
        instructions=INSTRUCTIONS,
        event_store=event_store,
    )
    records: list[EvalRecord] = []
    try:
        for index, case in enumerate(cases, start=1):
            record = await runner.run(case)
            records.append(record)
            await repository.record_attempt(
                attempt_from_record(record, eval_run_id=eval_run.eval_run_id)
            )
            _save_records(output_directory, records)
            status = "PASS" if record.grader_passed else "FAIL"
            print(
                f"[{index}/{len(cases)}] {case.task_id} {status} "
                f"duration_ms={record.duration_ms:.0f} "
                f"tokens={record.input_tokens + record.output_tokens}",
                flush=True,
            )
        completed = await repository.complete_run(eval_run.eval_run_id, QualityGatePolicy())
        assert completed.gate is not None
        (output_directory / "gate.json").write_text(
            completed.gate.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        (output_directory / "eval-run.json").write_text(
            completed.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        print(completed.gate.model_dump_json(indent=2), flush=True)
        return completed.gate.passed
    finally:
        await event_store.close()


def _save_records(output_directory: Path, records: list[EvalRecord]) -> None:
    (output_directory / "records.ndjson").write_text(
        records_to_ndjson(records) + "\n", encoding="utf-8"
    )
    (output_directory / "summary.json").write_text(
        summarize_records(records).model_dump_json(indent=2) + "\n", encoding="utf-8"
    )


def _load_cases(dataset: Path, overrides: Path) -> list[RealEvalCase]:
    raw: object = json.loads(dataset.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Real Eval Dataset must be a JSON list.")
    override_raw: object = json.loads(overrides.read_text(encoding="utf-8"))
    if not isinstance(override_raw, list):
        raise ValueError("Real Eval overrides must be a JSON list.")
    return apply_real_case_overrides(
        [RealEvalCase.model_validate(item) for item in cast(list[object], raw)],
        [RealEvalCase.model_validate(item) for item in cast(list[object], override_raw)],
    )


def _git_commit(project_root: Path) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=project_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="regression")
    parser.add_argument("--output-directory", type=Path)
    return parser.parse_args()


def main() -> None:
    arguments = parse_args()
    dataset = PROJECT_ROOT / "tests/evals/phase0b_real_cases.json"
    overrides = PROJECT_ROOT / "tests/evals/phase1_real_case_overrides.json"
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    configured = cast(Path | None, arguments.output_directory)
    output_directory = (
        configured.resolve()
        if configured is not None
        else PROJECT_ROOT / "workspace/phase1-real" / f"{timestamp}-{arguments.label}"
    )
    output_directory.mkdir(parents=True, exist_ok=False)
    raise SystemExit(
        0 if asyncio.run(run(_load_cases(dataset, overrides), output_directory)) else 1
    )


if __name__ == "__main__":
    main()
