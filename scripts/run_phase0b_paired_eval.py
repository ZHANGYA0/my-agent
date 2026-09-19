"""同模型、同任务条件下比较自研 Runtime 与 OpenAI Agents SDK."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any, cast
from uuid import uuid4

from agents import OpenAIProvider
from pydantic import BaseModel

from baselines.openai_agents.runner import run as run_sdk
from my_agent.application.service import AgentService
from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.providers.deepseek import DEEPSEEK_BASE_URL
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry

INSTRUCTIONS = "Return only the exact output requested. Do not explain or add formatting."
MAX_TURNS = 3


class PairedCase(BaseModel):
    task_id: str
    task_version: int = 1
    prompt: str
    expected_output: str


async def run_my_agent(
    case: PairedCase,
    *,
    provider: ModelGateway,
    model: str,
    workspace: Path,
) -> dict[str, Any]:
    store = InMemoryEventStore()
    registry = ToolRegistry()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=workspace, max_turns=MAX_TURNS),
    )
    service = AgentService(runtime, store)
    started_at = datetime.now(UTC)
    started = perf_counter()
    try:
        view = await service.start(case.prompt, model=model, instructions=INSTRUCTIONS)
    finally:
        await store.close()
    input_tokens = 0
    output_tokens = 0
    for event in view.events:
        if event.type != EventType.MODEL_COMPLETED:
            continue
        usage = event.payload.get("usage")
        if isinstance(usage, dict):
            typed_usage = cast(dict[str, object], usage)
            input_tokens += _integer(typed_usage.get("input_tokens"))
            output_tokens += _integer(typed_usage.get("output_tokens"))
    final_output = view.state.output or ""
    return {
        "schema_version": 1,
        "attempt_id": str(uuid4()),
        "task_id": case.task_id,
        "task_version": case.task_version,
        "agent_identity": "my-agent",
        "runtime_snapshot": {
            "runtime": "my-agent",
            "provider": "deepseek",
            "model": model,
            "instructions": INSTRUCTIONS,
            "max_turns": str(MAX_TURNS),
            "tools": "none",
        },
        "input": case.prompt,
        "started_at": started_at.isoformat(),
        "ended_at": datetime.now(UTC).isoformat(),
        "duration_ms": (perf_counter() - started) * 1_000,
        "final_status": view.state.status.value,
        "final_output": final_output,
        "trajectory": [event.model_dump(mode="json") for event in view.events],
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "human_interventions": 0,
        "grader_passed": final_output.strip() == case.expected_output,
        "grader_evidence": f"expected_exact={case.expected_output}",
    }


async def run() -> int:
    project_root, cases = _load_cases()

    settings = Settings(provider="deepseek", model=None)
    if settings.deepseek_api_key is None:
        raise ValueError("MY_AGENT_DEEPSEEK_API_KEY is required")
    raw_provider = build_provider(settings)
    my_provider = ModelGateway(
        raw_provider,
        ModelGatewayOptions(
            max_attempts=settings.model_max_attempts,
            timeout_seconds=settings.model_timeout_seconds,
            requests_per_minute=settings.model_requests_per_minute,
        ),
    )
    sdk_provider = OpenAIProvider(
        api_key=settings.deepseek_api_key.get_secret_value(),
        base_url=DEEPSEEK_BASE_URL,
        use_responses=True,
    )

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_directory = project_root / "workspace" / "phase0b-paired" / timestamp
    output_directory.mkdir(parents=True, exist_ok=False)
    attempts: list[dict[str, Any]] = []
    for index, case in enumerate(cases, start=1):
        own = await run_my_agent(
            case,
            provider=my_provider,
            model=settings.resolved_model,
            workspace=output_directory,
        )
        sdk = await run_sdk(
            case.prompt,
            task_id=case.task_id,
            model=settings.resolved_model,
            instructions=INSTRUCTIONS,
            max_turns=MAX_TURNS,
            model_provider=sdk_provider,
            include_echo_tool=False,
        )
        sdk["runtime_snapshot"]["provider"] = "deepseek"
        sdk["runtime_snapshot"]["tools"] = "none"
        sdk["grader_passed"] = str(sdk["final_output"]).strip() == case.expected_output
        sdk["grader_evidence"] = f"expected_exact={case.expected_output}"
        attempts.extend([own, sdk])
        _save(output_directory, attempts)
        print(
            f"[{index}/{len(cases)}] {case.task_id} "
            f"my-agent={'PASS' if own['grader_passed'] else 'FAIL'} "
            f"sdk={'PASS' if sdk['grader_passed'] else 'FAIL'}",
            flush=True,
        )
    return 0 if all(bool(item["grader_passed"]) for item in attempts) else 1


def _save(output_directory: Path, attempts: list[dict[str, Any]]) -> None:
    ndjson = "\n".join(
        json.dumps(item, ensure_ascii=False, default=_json_default) for item in attempts
    )
    (output_directory / "attempts.ndjson").write_text(ndjson + "\n", encoding="utf-8")
    identities = ("my-agent", "openai-agents-sdk")
    summary: dict[str, object] = {
        "conditions": {
            "provider": "deepseek",
            "model": str(attempts[0]["runtime_snapshot"]["model"]),
            "instructions": INSTRUCTIONS,
            "max_turns": MAX_TURNS,
            "tools": cast(list[str], []),
            "attempts_per_task_per_agent": 1,
        },
        "agents": {
            identity: _summarize([item for item in attempts if item["agent_identity"] == identity])
            for identity in identities
        },
    }
    (output_directory / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _load_cases() -> tuple[Path, list[PairedCase]]:
    project_root = Path(__file__).resolve().parents[1]
    dataset = project_root / "tests" / "evals" / "phase0b_paired_cases.json"
    raw_cases: object = json.loads(dataset.read_text(encoding="utf-8"))
    if not isinstance(raw_cases, list):
        raise ValueError("Paired eval dataset must be a JSON list.")
    cases = [PairedCase.model_validate(item) for item in cast(list[object], raw_cases)]
    return project_root, cases


def _summarize(records: list[dict[str, Any]]) -> dict[str, int | float]:
    durations = [float(record["duration_ms"]) for record in records]
    return {
        "attempts": len(records),
        "passed": sum(bool(record["grader_passed"]) for record in records),
        "pass_rate": sum(bool(record["grader_passed"]) for record in records) / len(records),
        "duration_p50_ms": median(durations),
        "input_tokens": sum(int(record["input_tokens"]) for record in records),
        "output_tokens": sum(int(record["output_tokens"]) for record in records),
        "human_interventions": sum(int(record["human_interventions"]) for record in records),
    }


def _integer(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _json_default(value: object) -> object:
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
