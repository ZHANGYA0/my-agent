"""GDPval public-input-only baseline, fresh cases and a hard per-case Agent timer.

Local delivery inspection is explicitly not an official GDPval quality grade.
Prepare freezes source and inputs; run launches each case once in its own process.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from collections import Counter
from collections.abc import AsyncIterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

if TYPE_CHECKING:
    from my_agent.application.service import RunView
    from my_agent.domain.events import AgentEvent
    from my_agent.tools.external_protocol import WebSearchResult

ROOT = Path(__file__).resolve().parents[1]


def read(p: str | Path) -> Any:
    return json.loads(Path(p).read_text(encoding="utf-8-sig"))


def save(p: str | Path, value: Any) -> None:
    with Path(p).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, default=str)


def append(p: str | Path, value: dict[str, Any]) -> None:
    with Path(p).open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {"at": datetime.now(UTC).isoformat(), **value}, ensure_ascii=False, default=str
            )
            + "\n"
        )


def arguments() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["prepare", "run", "worker"])
    p.add_argument("--output-directory", type=Path, required=True)
    p.add_argument("--selection", type=Path)
    p.add_argument("--input-root", type=Path)
    p.add_argument(
        "--sandbox-python",
        default="/home/iqiyi-zhangyao/.local/share/my-agent/gdpval-sandbox-pdf-compat-20261102-v1",
    )
    p.add_argument("--provider", choices=["deepseek", "volcengine"], default="volcengine")
    p.add_argument("--task-id")
    p.add_argument("--concurrency", type=int, choices=[1, 2], default=1)
    return p.parse_args()


def verify_snapshot(out: Path) -> dict[str, Any]:
    from my_agent.evals.gdpval import digest

    plan = read(out / "batch-plan.json")
    for name, value in read(out / "source-manifest.json")["files"].items():
        assert digest(out / "runtime-source" / name) == value, name
    assert len(plan["rows"]) == 10 and plan["max_seconds_per_Agent_case"] == 900
    return plan


def prepare(args: argparse.Namespace) -> None:
    from my_agent.evals.gdpval import digest, public_case, task_prompt

    out = args.output_directory.resolve()
    out.mkdir(exist_ok=False)
    selection = read(args.selection)
    assert len(selection["rows"]) == 10 and selection["max_seconds_per_Agent_case"] == 900
    inputs = read(args.input_root / "input-manifest.json")
    assert inputs["dataset_revision"] == selection["revision"]
    expected = {x["path"]: x["sha256"] for x in inputs["files"]}
    files: dict[str, str] = {}
    for source in (ROOT / "src").rglob("*"):
        if (
            source.is_file()
            and source.suffix in {".py", ".md"}
            and "__pycache__" not in source.parts
        ):
            name = source.relative_to(ROOT).as_posix()
            target = out / "runtime-source" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            files[name] = digest(target)
    for source in [
        ROOT / "scripts" / n for n in ["__init__.py", "run_gaia_eval.py", "run_gdpval_eval.py"]
    ]:
        name = source.relative_to(ROOT).as_posix()
        target = out / "runtime-source" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files[name] = digest(target)
    save(
        out / "source-manifest.json",
        {
            "at": datetime.now(UTC).isoformat(),
            "files": files,
            "sha256": __import__("hashlib")
            .sha256(json.dumps(files, sort_keys=True).encode())
            .hexdigest(),
            "Agent_changes_for_this_baseline": False,
        },
    )
    rows: list[dict[str, Any]] = []
    for raw in selection["rows"]:
        case = public_case(raw)
        case_root = out / "cases" / case["task_id"]
        workspace = case_root / "workspace"
        (workspace / "output_files").mkdir(parents=True, exist_ok=False)
        refs: dict[str, str] = {}
        for name in case["reference_files"]:
            source = args.input_root / name
            assert digest(source) == expected[name]
            target = workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            refs[name] = digest(target)
        save(case_root / "public-task.json", case)
        save(case_root / "reference-SHA.json", refs)
        (case_root / "original-prompt.txt").write_text(task_prompt(case), encoding="utf-8")
        rows.append(case)
    save(
        out / "batch-plan.json",
        {
            "at": datetime.now(UTC).isoformat(),
            "dataset": "openai/gdpval",
            "revision": selection["revision"],
            "selection_sha256": digest(args.selection),
            "selection_rule": selection["selection_rule"],
            "rows": rows,
            "max_seconds_per_Agent_case": 900,
            "max_turns": 200,
            "provider": args.provider,
            "model": "deepseek-v4.1-flash",
            "serial": args.concurrency == 1,
            "concurrency": args.concurrency,
            "sandbox_backend": "wsl_bubblewrap",
            "sandbox_python": args.sandbox_python,
            "command_network": "unshared network namespace; public web through reviewed tools only",
            "automatically_retry_failed_cases": False,
            "official_quality_grade": None,
            "timer_scope": (
                "One hard900s timer covers all Agent model/tool/approval resumptions; "
                "preparation and read-only evaluator inspection separately reported."
            ),
            "rubrics_and_expert_files_not_exposed_to_Agent": True,
            "no_automatic_candidate_retests_or_production_edits": True,
        },
    )
    save(
        out / "host-package-versions.json",
        dict(
            sorted(
                (d.metadata["Name"], d.version)
                for d in importlib.metadata.distributions()
                if d.metadata["Name"]
            )
        ),
    )
    print(json.dumps({"prepared": len(rows), "runtime_files": len(files), "models": 0}))


async def worker(out: Path, task_id: str) -> None:
    from my_agent.composition.bootstrap import build_container
    from my_agent.composition.settings import Settings
    from my_agent.domain.models import ApprovalDecision
    from my_agent.evals.gdpval import (
        ADAPTER_INSTRUCTIONS,
        benchmark_source,
        delivery_inventory,
        digest,
        exclusive_claim,
        provider_blocker,
    )
    from scripts.run_gaia_eval import (
        reviewed_readonly_browser_interaction_digest,
        reviewed_sandboxed_command_digest,
        reviewed_unreviewed_denial_digest,
        reviewed_web_download_digest,
        reviewed_web_read_digest,
        reviewed_workspace_image_digest,
    )

    plan = verify_snapshot(out)
    rows = [r for r in plan["rows"] if r["task_id"] == task_id]
    assert len(rows) == 1
    case = rows[0]
    directory = out / "cases" / task_id
    workspace = directory / "workspace"
    assert not (directory / "result.json").exists()
    assert read(out / "environment-readiness.json")["passed"] is True
    before = read(directory / "reference-SHA.json")
    assert all(digest(workspace / p) == v for p, v in before.items())
    settings = Settings(
        provider=plan["provider"],
        model=plan["model"],
        workspace=workspace,
        database_url=f"sqlite+aiosqlite:///{(directory / 'events.db').as_posix()}",
        api_capture_directory=directory / "api-exchanges",
        max_turns=plan["max_turns"],
        max_wall_time_seconds=900,
        terminal_synthesis_enabled=False,
        model_stream_transactional=True,
        network_allowed_domains=["*"],
        sandbox_backend="wsl_bubblewrap",
        sandbox_wsl_python_environment=plan["sandbox_python"],
        auto_approve_workspace_writes=True,
    )

    def search_filter(result: WebSearchResult) -> WebSearchResult:
        retained = [
            x
            for x in result.results
            if not benchmark_source(" ".join([x.url, x.title, x.snippet]), task_id)
        ]
        if len(retained) != len(result.results):
            append(
                directory / "excluded-search-hits.jsonl",
                {
                    "query": result.query,
                    "excluded": [x.model_dump() for x in result.results if x not in retained],
                },
            )
        return result.model_copy(update={"results": retained})

    components = await build_container(settings, web_search_result_filter=search_filter)
    exclusive_claim(
        out / "attempt-claims" / (task_id + ".json"),
        {
            "task_id": task_id,
            "source_manifest_sha256": digest(out / "source-manifest.json"),
            "plan_sha256": digest(out / "batch-plan.json"),
            "public_task_sha256": digest(directory / "public-task.json"),
            "max_seconds": 900,
            "max_turns": plan["max_turns"],
            "model": settings.resolved_model,
            "fresh_conversation": True,
            "expert_rubrics_and_deliveries_visible": False,
        },
    )
    save(
        directory / "run-config.json",
        {
            "at": datetime.now(UTC).isoformat(),
            "model": settings.resolved_model,
            "provider": settings.provider,
            "max_seconds": 900,
            "max_turns": settings.max_turns,
            "sandbox": settings.sandbox_backend,
            "sandbox_python": plan["sandbox_python"],
            "stream_transactional": settings.model_stream_transactional,
            "web_search_backend": settings.resolved_web_search_backend,
            "no_key_or_secret_values_in_this_receipt": True,
        },
    )
    run_id = None
    events: list[AgentEvent] = []

    async def consume(stream: AsyncIterator[AgentEvent]) -> RunView:
        nonlocal run_id
        async for event in stream:
            run_id = event.run_id
            events.append(event)
            with (directory / "events.jsonl").open("a", encoding="utf-8") as log:
                log.write(event.model_dump_json() + "\n")
        return await components.service.get(cast(UUID, run_id))

    started = time.monotonic()
    wall = datetime.now(UTC).isoformat()
    view = None
    stop = None
    error = None
    approvals: Counter[str] = Counter()
    try:
        async with asyncio.timeout(900):
            view = await consume(
                components.service.stream_start(
                    (directory / "original-prompt.txt").read_text(encoding="utf-8"),
                    model=settings.resolved_model,
                    instructions=ADAPTER_INSTRUCTIONS,
                )
            )
            for _ in range(plan["max_turns"] * 4):
                if view.state.status.value != "paused":
                    break
                call = view.state.pending_tool_call
                preview = view.state.pending_action_preview
                assert call is not None and preview is not None
                assert preview.details.get("arguments") == call.arguments
                web = call.name in {
                    "web_fetch",
                    "web_search",
                    "browser_render",
                    "web_download",
                    "exa_contents",
                    "web_batch_check",
                    "web_archive_search",
                }
                blocked = web and benchmark_source(json.dumps(call.arguments), task_id)
                allow = None
                if not blocked:
                    allow = (
                        reviewed_sandboxed_command_digest(view, "wsl_bubblewrap")
                        or reviewed_web_read_digest(
                            view, web_search_backend=settings.resolved_web_search_backend
                        )
                        or reviewed_web_download_digest(view, workspace)
                        or reviewed_workspace_image_digest(view, workspace)
                        or reviewed_readonly_browser_interaction_digest(view, workspace)
                    )
                decision = ApprovalDecision.APPROVE if allow else ApprovalDecision.DENY
                chosen = allow or reviewed_unreviewed_denial_digest(view)
                if chosen is None:
                    stop = "unreviewable_scope_stopped_without_approval"
                    break
                approvals[decision.value + ":" + call.name] += 1
                append(
                    directory / "approval-review.jsonl",
                    {
                        "tool": call.name,
                        "arguments": call.arguments,
                        "action_digest": chosen,
                        "decision": decision.value,
                        "benchmark_source_blocked": bool(blocked),
                    },
                )
                view = await consume(
                    components.service.stream_resume(
                        cast(UUID, run_id),
                        decision,
                        action_digest=chosen,
                        denial_reason=None
                        if allow
                        else (
                            "This action is outside the benchmark's reviewed "
                            "local-work/public-read scope. Do not access benchmark answers, "
                            "send messages or change external systems."
                        ),
                    )
                )
            else:
                stop = "approval_resumption_bound"
    except TimeoutError:
        stop = "Agent_hard900s_timeout"
    except Exception as exc:
        stop = "harness_or_runtime_exception"
        error = {
            "type": type(exc).__name__,
            "message": str(exc)[:1500],
            "traceback": traceback.format_exc(),
        }
    finally:
        task_seconds = time.monotonic() - started
        if stop is not None and run_id is not None:
            try:
                view = await asyncio.wait_for(components.service.cancel(run_id), timeout=10)
            except Exception as exc:
                save(
                    directory / "cancel-error.json",
                    {"type": type(exc).__name__, "message": str(exc)[:300]},
                )
        await components.close()
    result = {
        "task_id": task_id,
        "occupation": case["occupation"],
        "started_at": wall,
        "finished_at": datetime.now(UTC).isoformat(),
        "Agent_seconds": task_seconds,
        "including_close_seconds": time.monotonic() - started,
        "max_seconds": 900,
        "status": view.state.status.value if view else "no_view",
        "stop_reason": stop,
        "exception": error,
        "run_id": str(run_id),
        "output": view.state.output if view else None,
        "available_usage": view.state.usage.model_dump() if view else None,
        "cost_usd": None,
        "approvals": dict(approvals),
        "events": len(events),
        "event_types": dict(Counter(e.type.value for e in events)),
        "failure_events": [
            e.model_dump(mode="json")
            for e in events
            if e.type.value in {"model.failed", "run.failed", "tool.failed"}
        ],
        "official_GDPval_grade": None,
        "diagnostic_quality_review": "pending",
        "unchanged_references": {
            p: digest(workspace / p) == v if (workspace / p).is_file() else False
            for p, v in before.items()
        },
        "deliverables": delivery_inventory(workspace),
        "file_validity_is_not_quality_or_official_win": True,
        "new_Agent_capability_change": False,
    }
    result["provider_blocker"] = provider_blocker(result)
    save(directory / "result.json", result)
    print(
        json.dumps({k: result[k] for k in ["task_id", "status", "Agent_seconds", "stop_reason"]}),
        flush=True,
    )


def dispatch(out: Path) -> None:
    from my_agent.evals.gdpval import digest, exclusive_claim, provider_blocker

    plan = verify_snapshot(out)
    assert read(out / "environment-readiness.json")["passed"] is True
    exclusive_claim(
        out / "batch-claim.json",
        {
            "plan_SHA": digest(out / "batch-plan.json"),
            "manifest_SHA": digest(out / "source-manifest.json"),
            "tasks": [r["task_id"] for r in plan["rows"]],
            "concurrency": plan["concurrency"],
            "max_seconds_per_Agent_case": 900,
            "no_auto_retry": True,
        },
    )
    rows: list[dict[str, Any]] = []

    def launch(row: dict[str, Any]) -> dict[str, Any]:
        verify_snapshot(out)
        task_id = row["task_id"]
        directory = out / "cases" / task_id
        with (
            (directory / "worker.stdout.txt").open("x", encoding="utf-8") as stdout,
            (directory / "worker.stderr.txt").open("x", encoding="utf-8") as stderr,
        ):
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-I",
                    "-B",
                    str(out / "runtime-source/scripts/run_gdpval_eval.py"),
                    "worker",
                    "--output-directory",
                    str(out),
                    "--task-id",
                    task_id,
                ],
                stdout=stdout,
                stderr=stderr,
                cwd=out,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            save(
                directory / "worker-process.json",
                {"pid": proc.pid, "started_at": datetime.now(UTC).isoformat()},
            )
            try:
                code = proc.wait(timeout=1050)
            except subprocess.TimeoutExpired:
                save(
                    directory / "worker-supervisor-timeout.json",
                    {
                        "pid": proc.pid,
                        "Agent_budget_not_extended": True,
                        "supervisor_covers_import_setup900sAgent_and_cancellation_close": 1050,
                    },
                )
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                code = proc.wait(timeout=15)
        result_file = directory / "result.json"
        if not result_file.exists():
            return {
                "task_id": task_id,
                "worker_error": True,
                "returncode": code,
                "claim_preserved_no_automatic_repeat": True,
            }
        result = read(result_file)
        return {
            "task_id": task_id,
            "result": str(result_file),
            "result_sha256": digest(result_file),
            "status": result["status"],
            "files": len(result["deliverables"]),
            "seconds": result["Agent_seconds"],
            "official_grade": None,
            "stop_scheduling": bool(result.get("exception"))
            or provider_blocker(result) is not None,
        }

    pending = iter(plan["rows"])
    active: dict[Future[dict[str, Any]], str] = {}
    stop = False
    exhausted = False
    with ThreadPoolExecutor(max_workers=plan["concurrency"]) as pool:
        while active or not exhausted:
            if (out / "STOP_AFTER_CURRENT").exists():
                stop = True
            while not stop and not exhausted and len(active) < plan["concurrency"]:
                free = {d: shutil.disk_usage(d + ":/").free for d in ["C", "D"]}
                if min(free.values()) < 8 * 1024**3:
                    save(out / "space-stop.json", {"free": free, "floor_bytes": 8 * 1024**3})
                    stop = True
                    break
                try:
                    row = next(pending)
                except StopIteration:
                    exhausted = True
                    break
                append(
                    out / "progress.jsonl",
                    {
                        "type": "case-started-once",
                        "task_id": row["task_id"],
                        "free_bytes": free,
                        "concurrency_limit": plan["concurrency"],
                    },
                )
                active[pool.submit(launch, row)] = row["task_id"]
            if not active:
                break
            done, _ = wait(active, timeout=30, return_when=FIRST_COMPLETED)
            if not done:
                append(
                    out / "progress.jsonl",
                    {"type": "waiting-current-cases", "active": list(active.values())},
                )
            for future in done:
                task_id = active.pop(future)
                try:
                    result = future.result()
                except Exception as exc:
                    result = {
                        "task_id": task_id,
                        "worker_error": True,
                        "exception": type(exc).__name__ + ": " + str(exc)[:1000],
                    }
                rows.append(result)
                append(out / "progress.jsonl", {"type": "case-terminal", **result})
                save(
                    out / f"checkpoint-{len(rows):02d}.json",
                    {"rows": rows, "official_grade": None},
                )
                stop = (
                    stop
                    or result.get("worker_error", False)
                    or result.get("stop_scheduling", False)
                )
            if stop:
                exhausted = True
    save(
        out / "batch-terminal.json",
        {
            "at": datetime.now(UTC).isoformat(),
            "attempts": len(rows),
            "selected": len(plan["rows"]),
            "all_selected_terminal": len(rows) == len(plan["rows"]),
            "rows": rows,
            "official_quality_grades": None,
            "no_Agent_changes_or_retries": True,
        },
    )


def main() -> None:
    args = arguments()
    out = args.output_directory.resolve()
    if args.mode == "prepare":
        sys.path.insert(0, str(ROOT / "src"))
    else:
        sys.path.insert(0, str(out / "runtime-source/src"))
        sys.path.insert(1, str(out / "runtime-source"))
    if args.mode == "prepare":
        prepare(args)
    elif args.mode == "run":
        dispatch(out)
    else:
        asyncio.run(worker(out, args.task_id))


if __name__ == "__main__":
    main()
