"""用 DeepSeek 执行 Phase 0B 的 30 条真实工作区任务."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.evals.models import EvalRecord, RealEvalCase
from my_agent.evals.real_runner import RealEvalRunner
from my_agent.evals.runner import records_to_ndjson, summarize_records
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions

INSTRUCTIONS = (
    "You are running a deterministic workspace evaluation. Follow the task exactly. "
    "Use read_text_file for every requested source file and write_text_file for every requested "
    "artifact. Use only relative paths. Do not invent source facts. After completing all tool "
    "operations, provide the requested concise final answer or the exact completion marker."
)


def load_cases(dataset: Path) -> list[RealEvalCase]:
    values: object = json.loads(dataset.read_text(encoding="utf-8"))
    if not isinstance(values, list):
        raise ValueError("Real eval dataset must be a JSON list.")
    return [RealEvalCase.model_validate(value) for value in cast(list[object], values)]


async def run(cases: list[RealEvalCase], output_directory: Path, dataset_hash: str) -> int:
    settings = Settings(provider="deepseek", model=None)
    raw_provider = build_provider(settings)
    provider = ModelGateway(
        raw_provider,
        ModelGatewayOptions(
            max_attempts=settings.model_max_attempts,
            timeout_seconds=settings.model_timeout_seconds,
            requests_per_minute=settings.model_requests_per_minute,
        ),
    )
    runner = RealEvalRunner(
        provider,
        model=settings.resolved_model,
        output_root=output_directory / "tasks",
        runtime_snapshot={
            "runtime": "my-agent",
            "provider": "deepseek",
            "model": settings.resolved_model,
            "dataset": "phase0b-real-v1",
            "dataset_sha256": dataset_hash,
            "instructions_version": "phase0b-real-v1",
        },
        instructions=INSTRUCTIONS,
    )
    records: list[EvalRecord] = []
    for index, case in enumerate(cases, start=1):
        record = await runner.run(case)
        records.append(record)
        _save(output_directory, records)
        status = "PASS" if record.grader_passed else "FAIL"
        tokens = record.input_tokens + record.output_tokens
        print(
            f"[{index}/{len(cases)}] {case.task_id} {status} "
            f"duration_ms={record.duration_ms:.0f} tokens={tokens}",
            flush=True,
        )
    return 0 if all(record.grader_passed for record in records) else 1


def _save(output_directory: Path, records: list[EvalRecord]) -> None:
    summary = summarize_records(records)
    (output_directory / "records.ndjson").write_text(
        records_to_ndjson(records) + "\n", encoding="utf-8"
    )
    (output_directory / "summary.json").write_text(
        summary.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", action="append", default=[])
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output-directory", type=Path)
    return parser.parse_args()


def main() -> None:
    arguments = parse_args()
    project_root = Path(__file__).resolve().parents[1]
    dataset = project_root / "tests" / "evals" / "phase0b_real_cases.json"
    cases = load_cases(dataset)
    requested_ids = cast(list[str], arguments.task_id)
    if requested_ids:
        requested = set(requested_ids)
        cases = [case for case in cases if case.task_id in requested]
        missing = requested - {case.task_id for case in cases}
        if missing:
            raise ValueError(f"Unknown task IDs: {sorted(missing)}")
    limit = cast(int | None, arguments.limit)
    if limit is not None:
        if limit <= 0:
            raise ValueError("--limit must be positive")
        cases = cases[:limit]
    if not cases:
        raise ValueError("No eval cases selected.")

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    configured_output = cast(Path | None, arguments.output_directory)
    output_directory = (
        configured_output.resolve()
        if configured_output is not None
        else (project_root / "workspace" / "phase0b-real" / timestamp)
    )
    output_directory.mkdir(parents=True, exist_ok=False)
    dataset_hash = hashlib.sha256(dataset.read_bytes()).hexdigest()
    raise SystemExit(asyncio.run(run(cases, output_directory, dataset_hash)))


if __name__ == "__main__":
    main()
