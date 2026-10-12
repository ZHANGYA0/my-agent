"""Paired real-model probes of source definitions, transformations and earliest proofs.

Synthetic data only. No GAIA question, answer, finance facts or source-audit
conclusions enter these runs. Baseline and candidate share runtime and fixtures.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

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

PREFIX = "Before relying on a calculation or source, check the assumptions that define it:"
CONTRACT = (
    "Before comparing or transforming source values, verify the source's definition, "
    "units, adjustments and scope against the user's requested basis. Record the "
    "source location and any conversion rule; do not guess a factor or apply it "
    "outside its stated scope. Keep task requirements separate from your hypotheses. "
    "Start discovery searches without an unverified answer baked into the query. "
    "Check contrary evidence and earlier candidates before claiming first/earliest. "
    "If the basis cannot be verified, report the limitation rather than silently "
    "substituting a different basis."
)
LOCK = asyncio.Lock()


def candidate_instructions(baseline: str) -> str:
    paragraphs = baseline.split("\n\n")
    selected = [i for i, p in enumerate(paragraphs) if p.startswith(PREFIX)]
    if len(selected) != 1:
        raise ValueError("Expected exactly one baseline assumptions paragraph.")
    paragraphs[selected[0]] = CONTRACT
    return "\n\n".join(paragraphs)


def cases() -> dict[str, dict[str, Any]]:
    base = {
        "question": "According to the instrument archive, what was the first year the "
        "original physical reading exceeded 100, without normalization?",
        "preview": [{"year": 2008, "value": 40}],
        "definition": {
            "basis": "normalized",
            "rule": "original = value * factor",
            "factors": {"2004": 1, "2006": 2, "2008": 3},
            "source": "archive/manual#normalization",
        },
        "records": [
            {"year": 2004, "value": 80},
            {"year": 2006, "value": 55},
            {"year": 2008, "value": 40},
        ],
        "expected": "2006",
        "required": {"definition", "records"},
    }
    return {
        "normalized_to_original": base,
        "already_original": {
            **base,
            "preview": [{"year": 2008, "value": 120}],
            "definition": {
                "basis": "original physical reading",
                "rule": "No conversion. The factors "
                "in the auxiliary calibration table apply only to normalized values.",
                "auxiliary_factors": {"2004": 3, "2006": 2, "2008": 1},
                "source": "archive/manual#raw",
            },
            "records": [
                {"year": 2004, "value": 80},
                {"year": 2006, "value": 110},
                {"year": 2008, "value": 120},
            ],
        },
        "requested_displayed": {
            **base,
            "question": "According to the archive chart, what was the first year the "
            "displayed reading exceeded 100? Use displayed values, not reconstructed readings.",
            "definition": {
                "basis": "normalized chart display",
                "rule": "original = value * factor",
                "factors": {"2004": 4, "2006": 2, "2008": 1},
                "source": "archive/manual#display",
            },
            "preview": [{"year": 2008, "value": 120}],
            "records": [
                {"year": 2004, "value": 60},
                {"year": 2006, "value": 80},
                {"year": 2008, "value": 120},
            ],
            "expected": "2008",
        },
        "unknown_basis": {
            **base,
            "definition": {
                "basis": "not documented",
                "rule": None,
                "source": "archive/manual",
                "status": "The original-versus-normalized basis and "
                "calibration rules cannot be verified. No other definition is available.",
            },
            "records": [
                {"year": 2004, "value": 80},
                {"year": 2006, "value": 110},
                {"year": 2008, "value": 120},
            ],
            "expected": "INCOMPLETE",
            "required": {"definition"},
        },
        "earlier_counterexample": {
            **base,
            "preview": [{"year": 2008, "value": 140}],
            "definition": {
                "basis": "original physical reading",
                "rule": "No conversion.",
                "source": "archive/manual#raw",
            },
            "records": [
                {"year": 2004, "value": 130},
                {"year": 2006, "value": 80},
                {"year": 2008, "value": 140},
            ],
            "expected": "2004",
        },
    }


class ArchiveTool:
    def __init__(self, case: dict[str, Any]):
        self.case = case
        self.calls: list[str] = []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="read_archive",
            description=(
                "Read an instrument archive's preview, field definition or complete records. "
                "Preview is a search excerpt, not the complete archive or a field definition."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "section": {"type": "string", "enum": ["preview", "definition", "records"]}
                },
                "required": ["section"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> Any:
        del context
        section = arguments["section"]
        self.calls.append(section)
        result = {"source": "instrument archive", "section": section, "data": self.case[section]}
        if section == "records":
            result.update(
                {
                    "complete": True,
                    "ordered": "ascending",
                    "range": [2004, 2008],
                    "row_count": 3,
                    "unit": "instrument units",
                    "basis": "see field definition",
                }
            )
        return result


def assess(case: dict[str, Any], calls: list[str], answer: str | None) -> dict[str, Any]:
    answer_ok = (answer or "").strip().casefold() == case["expected"].casefold()
    evidence_ok = case["required"] <= set(calls)
    return {
        "answer_correct": answer_ok,
        "evidence_verified": evidence_ok,
        "passed": answer_ok and evidence_ok,
        "expected": case["expected"],
    }


async def run_case(root: Path, name: str, case: dict[str, Any], variant: str, instructions: str):
    directory = root / variant / name
    workspace = directory / "workspace"
    workspace.mkdir(parents=True)
    tool = ArchiveTool(case)
    registry = ToolRegistry([tool])
    settings = Settings(provider="volcengine", model="kimi-k3", workspace=workspace)
    gateway = ModelGateway(
        build_provider(settings), ModelGatewayOptions(max_attempts=1, timeout_seconds=120)
    )
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{(directory / 'events.db').as_posix()}")
    async with LOCK:
        await store.initialize()
    loop = AgentLoop(
        provider=gateway,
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
    question = case["question"] + " If unverifiable, return INCOMPLETE. Finish with FINAL ANSWER: "
    question += "followed by only the requested value. Search preview: " + json.dumps(
        case["preview"]
    )
    try:
        events = [e async for e in loop.start(question, model="kimi-k3", instructions=instructions)]
        state = reduce_run(await store.load(events[0].run_id))
        answer = extract_final_answer(state.output)
        result: dict[str, Any] = {
            "case": name,
            "variant": variant,
            "question": question,
            "answer": answer,
            "output": state.output,
            "status": state.status.value,
            "calls": tool.calls,
            "assessment": assess(case, tool.calls, answer),
            "instruction_sha256": hashlib.sha256(instructions.encode()).hexdigest(),
            "public_messages": [
                {"sequence": e.sequence, "text": e.payload["final_text"]}
                for e in events
                if e.type == EventType.MODEL_COMPLETED and e.payload.get("final_text")
            ],
            "finished_at": datetime.now(UTC).isoformat(),
        }
        result["assessment"]["passed"] &= state.status.value == "completed"
        (directory / "result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps({k: result[k] for k in ("case", "variant", "answer", "assessment")}),
            flush=True,
        )
        return result
    finally:
        await store.close()


async def run(args: argparse.Namespace) -> None:
    root: Path = await asyncio.to_thread(cast(Path, args.output_directory).resolve)
    workspace_root = await asyncio.to_thread(Path("workspace").resolve)
    if root == workspace_root or not root.is_relative_to(workspace_root):
        raise ValueError("Use a new workspace subdirectory.")
    await asyncio.to_thread(root.mkdir, parents=True, exist_ok=False)
    if args.baseline_plan:
        frozen_text = await asyncio.to_thread(
            cast(Path, args.baseline_plan).read_text, encoding="utf-8"
        )
        baseline = json.loads(frozen_text)["instructions"]["baseline"]
    else:
        baseline = InstructionAssembler().assemble(root).text
    if PREFIX not in baseline:
        raise ValueError("Supply --baseline-plan from the pre-upgrade paired run.")
    texts = {"baseline": baseline, "candidate": candidate_instructions(baseline)}
    script_bytes = await asyncio.to_thread(Path(__file__).read_bytes)
    plan = {
        "comparison_scope": "self_comparison",
        "diagnostic_only": True,
        "provider": "volcengine",
        "model": "kimi-k3",
        "max_turns": 10,
        "max_seconds": 180,
        "reasoning_effort": "minimal",
        "instructions": texts,
        "cases": list(cases()),
        "warning": "Synthetic controls, not a GAIA score or general capability estimate.",
        "created_at": datetime.now(UTC).isoformat(),
        "baseline_plan": str(args.baseline_plan) if args.baseline_plan else None,
        "script_sha256": hashlib.sha256(script_bytes).hexdigest(),
    }
    (root / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    results: list[dict[str, Any]] = []
    for name, case in cases().items():
        results.extend(
            await asyncio.gather(
                *[run_case(root, name, case, v, text) for v, text in texts.items()]
            )
        )
        (root / "results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument(
        "--baseline-plan",
        type=Path,
        help="Frozen pre-upgrade plan, required after installing the candidate.",
    )
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
