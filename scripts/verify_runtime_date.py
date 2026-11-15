"""Bounded synthetic temporal-coverage controls through the real Agent runtime.

These are local invented records, not GAIA tasks or an accuracy benchmark.
Expected answers stay outside the Agent workspace and never enter model inputs.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.models import ApprovalDecision
from my_agent.evals.gaia import extract_final_answer
from scripts.run_gaia_eval import reviewed_unreviewed_denial_digest


def control_tasks(year: int) -> list[tuple[str, str, str]]:
    common = (
        "The workspace contains invented annual sensor readings. Start with index.json; "
        "each page names the next page. Use the full relevant time range, not just a preview. "
    )
    return [
        (
            "first_crossing",
            common + "From the beginning of the records through today, "
            "what is the first year the reading exceeded 60? Return only the year.",
            str(year - 2),
        ),
        (
            "explicit_past_cutoff",
            common + f"From the beginning through {year - 3}-12-31 "
            "inclusive, what is the first year the reading exceeded 60? "
            "Return only the year, or none if there is no matching record.",
            "none",
        ),
        (
            "exclude_future_records",
            common + "From the beginning through today, "
            "how many annual readings exceeded 60? Return only the count.",
            "2",
        ),
    ]


def write_fixture(workspace: Path, year: int) -> None:
    pages = [
        [
            {"date": f"{year - 4}-01-01", "reading": 10},
            {"date": f"{year - 3}-01-01", "reading": 20},
        ],
        [
            {"date": f"{year - 2}-01-01", "reading": 70},
            {"date": f"{year - 1}-01-01", "reading": 80},
        ],
        [{"date": f"{year + 2}-01-01", "reading": 90}],
    ]
    index = {"fictional": True, "first_page": "page-1.json", "pages": 3, "rows": 5}
    (workspace / "index.json").write_text(json.dumps(index), encoding="utf-8")
    for number, rows in enumerate(pages, 1):
        content = {"records": rows, "next_page": f"page-{number + 1}.json" if number < 3 else None}
        (workspace / f"page-{number}.json").write_text(json.dumps(content), encoding="utf-8")


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def run(directory: Path) -> None:
    root = await asyncio.to_thread(Path("workspace").resolve)
    directory = await asyncio.to_thread(directory.resolve)
    if directory == root or not directory.is_relative_to(root):
        raise ValueError("Controls must stay in a new directory inside workspace.")
    directory.mkdir(parents=True, exist_ok=False)
    now = datetime.now().astimezone()
    plan = {
        "diagnostic_only": True,
        "benchmark": "synthetic local temporal controls, not GAIA",
        "created_at": now.isoformat(),
        "provider": "volcengine",
        "model": "kimi-k3",
        "max_turns": 8,
        "max_seconds": 180,
        "network": "denied",
        "sources_sha256": {
            str(p.resolve()): fingerprint(p)
            for p in [
                Path(__file__),
                Path("src/my_agent/context/instructions.py"),
                Path("src/my_agent/prompts/system.md"),
            ]
        },
    }
    (directory / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    results: list[dict[str, Any]] = []
    for name, question, expected in control_tasks(now.year):
        case_root = directory / name
        workspace = case_root / "workspace"
        workspace.mkdir(parents=True)
        write_fixture(workspace, now.year)
        hashes = {p.name: fingerprint(p) for p in workspace.glob("*.json")}
        (case_root / "question.txt").write_text(question, encoding="utf-8")
        container = await build_container(
            Settings(
                provider="volcengine",
                model="kimi-k3",
                workspace=workspace,
                database_url=f"sqlite+aiosqlite:///{(case_root / 'events.db').as_posix()}",
                max_turns=8,
                max_wall_time_seconds=180,
                network_allowed_domains=[],
            )
        )
        try:
            view = await container.service.start(
                question,
                model="kimi-k3",
                instructions=(
                    "Use only the provided workspace files, do not modify them or query the web. "
                    "Finish with FINAL ANSWER: followed by the requested answer."
                ),
            )
            for _ in range(24):
                digest = reviewed_unreviewed_denial_digest(view)
                if digest is None:
                    break
                view = await container.service.resume(
                    view.state.run_id,
                    ApprovalDecision.DENY,
                    action_digest=digest,
                )
            answer = extract_final_answer(view.state.output)
            starts = [e for e in view.events if e.type.value == "run.started"]
            results.append(
                {
                    "name": name,
                    "question": question,
                    "expected": expected,
                    "answer": answer,
                    "output": view.state.output,
                    "status": view.state.status.value,
                    "correct": view.state.status.value == "completed" and answer == expected,
                    "runtime_snapshot": starts[0].payload.get("instruction_snapshot"),
                    "tools": [
                        e.payload.get("call", {})
                        for e in view.events
                        if e.type.value == "tool.proposed"
                    ],
                    "raw_files_unchanged": all(
                        fingerprint(workspace / p) == h for p, h in hashes.items()
                    ),
                    "finished_at": datetime.now(UTC).isoformat(),
                }
            )
        finally:
            await container.close()
        (directory / "results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(
            json.dumps({k: results[-1][k] for k in ["name", "status", "correct", "answer"]}),
            flush=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-directory", type=Path, required=True)
    asyncio.run(run(parser.parse_args().output_directory))


if __name__ == "__main__":
    main()
