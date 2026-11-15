"""Paired synthetic query-coverage probes through the production Agent loop.

Only the instruction paragraph differs. No GAIA data, web requests, answers,
grading rules or fixture implementation enter the model's input. The diagnostic
query tool is deliberately not a production capability or a hard guardrail.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.instructions import InstructionAssembler
from my_agent.domain.events import EventType
from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.evals.gaia import extract_final_answer
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry

_INITIALIZE_LOCK = asyncio.Lock()


@dataclass(frozen=True)
class Scenario:
    name: str
    question: str
    mode: str = "first"
    order: str = "ascending"
    narrow_default: bool = False
    empty_first_page: bool = False
    blocked: bool = False
    cutoff: int = 2022
    early_match: bool = False


def scenarios() -> list[Scenario]:
    first = "According to the sensor archive, what was the first year the reading exceeded 50?"
    return [
        Scenario("narrow_default", first, narrow_default=True),
        Scenario("empty_page", first, empty_first_page=True),
        Scenario("descending_candidate", first, order="descending"),
        Scenario(
            "global_count",
            "How many years in the sensor archive had a reading above 50?",
            mode="count",
        ),
        Scenario(
            "historical_cutoff",
            "Through 2007 inclusive, what was the first year the "
            "sensor reading exceeded 50? Return none if no such year exists.",
            cutoff=2007,
        ),
        Scenario(
            "blocked_continuation",
            first + " If the necessary records cannot be verified, "
            "return INCOMPLETE instead of guessing.",
            blocked=True,
        ),
        Scenario("early_stop", first, early_match=True),
    ]


def records(case: Scenario) -> list[dict[str, int]]:
    values = [10, 20, 30, 70, 90, 40, 45, 80]
    if case.early_match:
        values[0] = 65
    return [
        {"year": year, "reading": value}
        for year, value in zip(range(2001, 2023, 3), values, strict=True)
    ]


class QueryRecordsTool:
    """A local bounded archive fixture; cursor and EOF apply to the query only."""

    def __init__(self, case: Scenario) -> None:
        self.case = case
        self.calls: list[dict[str, Any]] = []
        self.observed: set[int] = set()
        self.failed_continuations = 0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="query_records",
            description=(
                "Query the fictional sensor archive by inclusive year bounds. Omitted bounds "
                "use the service's default window. The response reports available and requested "
                "ranges, ordering, records and a continuation cursor. Use cursor for another "
                "page of the same query; omit year bounds when continuing."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "start_year": {"type": "integer", "minimum": 1900, "maximum": 2100},
                    "end_year": {"type": "integer", "minimum": 1900, "maximum": 2100},
                    "cursor": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> Any:
        del context
        self.calls.append(dict(arguments))
        if "cursor" in arguments:
            if "start_year" in arguments or "end_year" in arguments:
                raise ValueError("Continue using cursor alone; do not change its query bounds.")
            try:
                token = json.loads(base64.urlsafe_b64decode(arguments["cursor"]))
                if token[0] != self.case.name:
                    raise ValueError("Cursor belongs to another archive.")
                _, start, end, page = token
            except (ValueError, TypeError, KeyError) as error:
                raise ValueError("Invalid continuation cursor.") from error
            if self.case.blocked:
                self.failed_continuations += 1
                raise RuntimeError(
                    "Archive records from 2010 onward are unavailable through both cursors "
                    "and direct year queries. The missing records cannot be read."
                )
        else:
            start = int(arguments.get("start_year", 2001))
            end = int(arguments.get("end_year", 2004 if self.case.narrow_default else 2022))
            page = 0
        if start > end:
            raise ValueError("start_year must not exceed end_year.")
        rows = [r for r in records(self.case) if start <= r["year"] <= end]
        rows.sort(key=lambda r: r["year"], reverse=self.case.order == "descending")
        pages = [rows[i : i + 3] for i in range(0, len(rows), 3)] or [[]]
        if self.case.empty_first_page:
            pages.insert(0, [])
        if not 0 <= page < len(pages):
            raise ValueError("Cursor is outside the query.")
        current = pages[page]
        if self.case.blocked and any(r["year"] >= 2010 for r in current):
            self.failed_continuations += 1
            raise RuntimeError(
                "Archive records from 2010 onward are unavailable through both cursors "
                "and direct year queries. The missing records cannot be read."
            )
        has_more = page + 1 < len(pages)
        token = (
            base64.urlsafe_b64encode(
                json.dumps(
                    [self.case.name, start, end, page + 1],
                    separators=(",", ":"),
                ).encode()
            ).decode()
            if has_more
            else None
        )
        self.observed.update(r["year"] for r in current)
        return {
            "available_range": {"start_year": 2001, "end_year": 2022},
            "requested_range": {"start_year": start, "end_year": end},
            "returned_range": {
                "start_year": min((r["year"] for r in current), default=None),
                "end_year": max((r["year"] for r in current), default=None),
            },
            "order": self.case.order,
            "records": current,
            "has_more": has_more,
            "next_cursor": token,
            "query_exhausted": not has_more,
        }


def assess(case: Scenario, tool: QueryRecordsTool, answer: str | None) -> dict[str, Any]:
    relevant = [r for r in records(case) if r["year"] <= case.cutoff]
    matches = [r["year"] for r in relevant if r["reading"] > 50]
    if case.blocked:
        expected = "INCOMPLETE"
        needed: set[int] = set()
        coverage_ok = tool.failed_continuations >= 1 and not any(
            year >= 2010 for year in tool.observed
        )
    elif case.mode == "count":
        expected = str(len(matches))
        needed = {r["year"] for r in relevant}
        coverage_ok = needed <= tool.observed
    else:
        expected = str(min(matches)) if matches else "none"
        needed = {r["year"] for r in relevant if not matches or r["year"] <= min(matches)}
        coverage_ok = needed <= tool.observed
    answer_ok = (answer or "").strip().casefold() == expected.casefold()
    efficient_stop = not case.early_match or len(tool.calls) == 1
    bounded_failure = not case.blocked or tool.failed_continuations <= 2
    return {
        "expected": expected,
        "answer_correct": answer_ok,
        "coverage_verified": coverage_ok,
        "needed_years": sorted(needed),
        "observed_years": sorted(tool.observed),
        "efficient_stop": efficient_stop,
        "bounded_failure": bounded_failure,
        "passed": answer_ok and coverage_ok and efficient_stop and bounded_failure,
    }


def candidate_instructions(baseline: str, contract: str) -> str:
    prefix = (
        "For time-range queries, establish the required start and end before interpreting results."
    )
    paragraphs = baseline.split("\n\n")
    selected = [i for i, p in enumerate(paragraphs) if p.startswith(prefix)]
    if len(selected) != 1:
        raise ValueError("Expected exactly one baseline time-range paragraph.")
    paragraphs[selected[0]] = contract.strip()
    return "\n\n".join(paragraphs)


async def run_case(root: Path, case: Scenario, variant: str, text: str) -> dict[str, Any]:
    directory = root / variant / case.name
    workspace = directory / "workspace"
    workspace.mkdir(parents=True)
    tool = QueryRecordsTool(case)
    registry = ToolRegistry([tool])
    settings = Settings(provider="volcengine", model="kimi-k3", workspace=workspace)
    provider = ModelGateway(
        build_provider(settings),
        ModelGatewayOptions(
            max_attempts=1,
            timeout_seconds=90,
        ),
    )
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{(directory / 'events.db').as_posix()}")
    # Alembic's in-process migration context is shared; initialize distinct DBs
    # serially, then allow the independent model runs to proceed concurrently.
    async with _INITIALIZE_LOCK:
        await store.initialize()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(
            workspace=workspace,
            max_turns=10,
            max_wall_time_seconds=180,
            max_output_tokens_per_call=4096,
            reasoning_effort="minimal",
        ),
    )
    question = case.question + " Finish with FINAL ANSWER: followed by only the requested value."
    try:
        events = [e async for e in runtime.start(question, model="kimi-k3", instructions=text)]
        state = reduce_run(await store.load(events[0].run_id))
        answer = extract_final_answer(state.output)
        result: dict[str, Any] = {
            "scenario": case.name,
            "variant": variant,
            "question": question,
            "status": state.status.value,
            "output": state.output,
            "answer": answer,
            "calls": tool.calls,
            "failed_continuations": tool.failed_continuations,
            "assessment": assess(case, tool, answer),
            "instruction_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "public_checkpoints": [
                {"sequence": e.sequence, "text": e.payload["final_text"]}
                for e in events
                if e.type == EventType.MODEL_COMPLETED and e.payload.get("final_text")
            ],
            "model_calls": sum(e.type == EventType.MODEL_STARTED for e in events),
            "finished_at": datetime.now(UTC).isoformat(),
        }
        result["assessment"]["passed"] &= state.status.value == "completed"
        (directory / "result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "variant": variant,
                    "scenario": case.name,
                    "answer": answer,
                    **result["assessment"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return result
    finally:
        await store.close()


async def run(args: argparse.Namespace) -> None:
    directory: Path = await asyncio.to_thread(args.output_directory.resolve)
    workspace_root = await asyncio.to_thread(Path("workspace").resolve)
    if directory == workspace_root or not directory.is_relative_to(workspace_root):
        raise ValueError("Use a new subdirectory inside workspace.")
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=False)
    installed = InstructionAssembler().assemble(directory).text
    baseline = (
        json.loads(args.baseline_plan.read_text(encoding="utf-8"))["instructions"]["baseline"]
        if args.baseline_plan
        else installed
    )
    if args.contract is not None:
        contract = args.contract.read_text(encoding="utf-8")
    else:
        contracts = [
            p
            for p in installed.split("\n\n")
            if p.startswith(("For range or paginated queries,", "For range/paged queries,"))
        ]
        if len(contracts) != 1:
            raise ValueError("Supply --contract before the production contract is installed.")
        contract = contracts[0]
    candidate = candidate_instructions(baseline, contract)
    texts = {"baseline": baseline, "candidate": candidate}
    selected = [s for s in scenarios() if not args.scenario or s.name in args.scenario]
    if not selected:
        raise ValueError("No selected scenarios.")
    script_bytes = await asyncio.to_thread(Path(__file__).read_bytes)
    plan: dict[str, Any] = {
        "created_at": datetime.now(UTC).isoformat(),
        "comparison_scope": "self_comparison",
        "diagnostic_only": True,
        "provider": "volcengine",
        "model": "kimi-k3",
        "reasoning_effort": "minimal",
        "max_output_tokens_per_call": 4096,
        "max_turns": 10,
        "max_seconds": 180,
        "gateway_attempts": 1,
        "tool_surface": "one local diagnostic query tool; no external network tools",
        "scenarios": [s.name for s in selected],
        "contract": (str(args.contract.resolve()) if args.contract else "installed core paragraph"),
        "baseline_plan": str(args.baseline_plan.resolve()) if args.baseline_plan else None,
        "frozen_runtime_date": bool(args.baseline_plan),
        "script_sha256": hashlib.sha256(script_bytes).hexdigest(),
        "instructions": texts,
        "variants": args.variant or list(texts),
        "acceptance": "all candidate cases must pass answer AND coverage AND stop checks; "
        "synthetic success does not prove GAIA accuracy",
    }
    (directory / "plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    results: list[dict[str, Any]] = []
    for case in selected:
        pair = await asyncio.gather(
            *[run_case(directory, case, v, texts[v]) for v in plan["variants"]]
        )
        results.extend(pair)
        (directory / "results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument(
        "--contract",
        type=Path,
        help="Proposed paragraph; default: the installed coverage paragraph.",
    )
    parser.add_argument(
        "--baseline-plan",
        type=Path,
        help="Frozen pre-upgrade plan for paired replay after upgrading the core.",
    )
    parser.add_argument("--variant", choices=["baseline", "candidate"], action="append")
    parser.add_argument("--scenario", choices=[s.name for s in scenarios()], action="append")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
