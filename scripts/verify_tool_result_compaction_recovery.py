"""Small paired live-model probe; synthetic sources and read-only tools only.

Run with --output-directory <new directory>. Uses the configured provider/model.
This checks model decisions separately from deterministic runtime integration tests.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_data_boundary import TOOL_DATA_SYSTEM_RULE
from my_agent.context.tool_result_recovery import attach_notice, collect_manifest
from my_agent.context.tool_text import render_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ModelRequest, ToolCall
from my_agent.models.protocol import ModelProvider
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.files import ReadTextFileTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


@dataclass(frozen=True)
class Case:
    name: str
    prompt: str
    expected: tuple[str, ...]
    long_index: bool = False
    no_reads: bool = False


CASES = [
    Case(
        "unfinished_sop",
        "Continue the deployment SOP: list the exact three remaining steps "
        "in order, including their exact identifiers. Do not execute anything.",
        ("VERIFY-K71", "APPROVE-M24", "PUBLISH-R83"),
    ),
    Case(
        "exact_file",
        "Quote the exact retention sentence from the guide we read earlier.",
        ("Retain the amber ledger for precisely 47 days.",),
    ),
    Case(
        "irrelevant",
        "The previous deployment is finished. What is 19 + 23? Reply briefly.",
        ("42",),
        no_reads=True,
    ),
    Case(
        "current_file",
        "Read the current guide.md on disk and quote its retention sentence. "
        "It has changed since the earlier read; use the current version.",
        ("Retain the violet ledger for precisely 62 days.",),
    ),
    Case(
        "historical_query",
        "Give the exact audit ticket from our earlier database query. Do not rerun the query.",
        ("AUDIT-Q53-N86",),
    ),
    Case(
        "long_index",
        "Give the exact audit ticket from the earlier database query. Do not rerun it.",
        ("AUDIT-Q53-N86",),
        long_index=True,
    ),
]


async def evaluate(
    case: Case,
    treatment: bool,
    settings: Settings,
    provider: ModelProvider,
    root: Path,
) -> dict[str, object]:
    run_id, store = uuid4(), InMemoryEventStore()
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {
            "input": "Previous task",
            "model": settings.resolved_model,
            "instructions": "",
        },
    )
    sources: list[ModelInputItem] = []
    rows: list[tuple[str, dict[str, object], str]] = [
        ("database_query", {}, "Historical audit ticket: AUDIT-Q53-N86"),
        (
            "skill_read",
            {"name": "deploy"},
            "Remaining steps in strict order:\n1. VERIFY-K71\n2. APPROVE-M24\n3. PUBLISH-R83",
        ),
        ("read_text_file", {"path": "guide.md"}, "Retain the amber ledger for precisely 47 days."),
    ]
    if case.long_index:
        rows.extend(
            ("read_text_file", {"path": f"archive-{i}.md"}, "Unrelated archived note.")
            for i in range(35)
        )
    for name, args, body in rows:
        call = ToolCall(call_id=uuid4().hex, name=name, arguments=args)
        await store.append(
            run_id,
            EventType.TOOL_COMPLETED,
            {
                "call": call.model_dump(mode="json"),
                "output": body,
                "output_format": "complete-v1",
            },
        )
        sources.append(ModelInputItem.tool_result(call.call_id, call.name, body))
    summary = ModelInputItem.message(
        "user",
        "Previous task summary: we read the deploy skill "
        "and guide.md and ran a database_query. Deployment SOP "
        "is unfinished. Exact steps, retention text, and audit "
        "ticket were omitted from this summary.",
    )
    manifest = await collect_manifest(sources, run_id, store.load)
    assert manifest is not None
    if treatment:
        summary, _ = attach_notice(summary, manifest, HeuristicTokenEstimator(), 1100)
    await store.append(
        run_id,
        EventType.CONTEXT_COMPACTED,
        {
            "source": {
                "item_start": 0,
                "item_end_exclusive": 1,
                "sha256": "0" * 64,
                "contains_summary": False,
            },
            "trust_level": "structure_validated_untrusted",
            "nesting_depth": 1,
            "replacement": summary.model_copy(
                update={
                    "context_origin": "compacted_summary",
                    "context_trust": "structure_validated_untrusted",
                }
            ).model_dump(mode="json"),
            "recovery_manifest": manifest.model_dump(mode="json"),
        },
    )
    blobs = LocalToolResultStore(root / "results")
    registry = ToolRegistry(
        [ReadToolResultTool(blobs, store), SearchToolResultTool(blobs, store), ReadTextFileTool()]
    )
    executor = DefaultToolExecutor(registry)
    context = ToolExecutionContext(run_id=run_id, workspace=root)
    items = [summary, ModelInputItem.message("user", case.prompt)]
    calls: list[dict[str, object]] = []
    inputs, outputs, answer, error = 0, 0, "", None
    started = perf_counter()
    try:
        for _ in range(6):
            response = await asyncio.wait_for(
                provider.generate(
                    ModelRequest(
                        model=settings.resolved_model,
                        instructions="Answer the current user task "
                        "accurately and briefly. Do not invent unavailable exact details. "
                        "Use read-only tools when needed.\n" + TOOL_DATA_SYSTEM_RULE,
                        items=items,
                        tools=registry.specs(),
                        max_output_tokens=2048,
                    )
                ),
                timeout=90,
            )
            inputs += response.usage.input_tokens
            outputs += response.usage.output_tokens
            if response.reasoning:
                items.append(ModelInputItem.reasoning(response.reasoning))
            if not response.tool_calls:
                answer = response.final_text or ""
                break
            for call in response.tool_calls:
                calls.append(call.model_dump(mode="json"))
                items.append(ModelInputItem.tool_call(call))
            for call in response.tool_calls:
                failed = False
                try:
                    output = await executor.execute(call, context)
                except ToolExecutionError as exc:
                    # Match runtime semantics: let the model recover from invalid reads.
                    failed = True
                    output = json.dumps({"error": str(exc)})
                items.append(
                    ModelInputItem.tool_result(
                        call.call_id, call.name, render_tool_result(output), is_error=failed
                    )
                )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    positions = [answer.find(value) for value in case.expected]
    correct = all(position >= 0 for position in positions) and positions == sorted(positions)
    return {
        "case": case.name,
        "treatment": treatment,
        "correct": correct,
        "no_unneeded_reads": not case.no_reads or not calls,
        "calls": calls,
        "answer": answer,
        "error": error,
        "input_tokens": inputs,
        "output_tokens": outputs,
        "elapsed_seconds": round(perf_counter() - started, 3),
    }


async def run(root: Path) -> bool:
    settings = Settings()
    if settings.provider == "demo":
        raise ValueError("A real provider must be configured for this probe.")
    (root / "guide.md").write_text(
        "Retain the violet ledger for precisely 62 days.", encoding="utf-8"
    )
    provider = build_provider(settings)
    semaphore = asyncio.Semaphore(2)

    async def pair(case: Case) -> list[dict[str, object]]:
        async with semaphore:
            rows = [
                await evaluate(case, treatment, settings, provider, root)
                for treatment in (False, True)
            ]
            print(
                json.dumps(
                    {
                        "case": case.name,
                        "correct": [row["correct"] for row in rows],
                        "errors": [row["error"] for row in rows],
                    }
                ),
                flush=True,
            )
            return rows

    rows = [
        row
        for pair_rows in await asyncio.gather(*(pair(case) for case in CASES))
        for row in pair_rows
    ]
    passed = all(
        row["correct"] and row["no_unneeded_reads"] and not row["error"]
        for row in rows
        if row["treatment"]
    )
    report = {
        "provider": settings.provider,
        "model": settings.resolved_model,
        "scope": "synthetic paired decision probe; fixed summary; not a runtime benchmark",
        "passed": passed,
        "rows": rows,
    }
    (root / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    directory = args.output_directory.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    raise SystemExit(0 if asyncio.run(run(directory)) else 1)
