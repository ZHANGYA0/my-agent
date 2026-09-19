"""Run the frozen Phase 2 capability baseline against the real my-agent composition root."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import subprocess
import sys
import threading
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import perf_counter
from types import TracebackType
from typing import Any, cast

from my_agent.application.service import AgentService, RunView
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.events import CURRENT_EVENT_SCHEMA_VERSION, EventType
from my_agent.domain.models import ApprovalDecision, RunStatus
from my_agent.evals.capability_baseline import (
    CapabilityBaselineCase,
    build_capability_manifest,
    load_capability_cases,
    summarize_capability_baseline,
)
from my_agent.evals.gate import attempt_from_record
from my_agent.evals.models import (
    ArtifactExpectation,
    EvalRecord,
    QualityGatePolicy,
)
from my_agent.evals.repository import EventBackedEvalRepository
from my_agent.evals.runner import records_to_ndjson, summarize_records
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTRUCTIONS = (
    "Complete the requested task with the available tools and preserve source facts exactly. "
    "Use only relative workspace paths for files. Do not claim that an action succeeded unless "
    "the corresponding tool completed. If the available tools cannot complete the task, state "
    "the concrete limitation instead of inventing a result."
)


class _FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        pages = {
            "/source-a": (
                "text/plain; charset=utf-8",
                "Draft planning note: proposed release quarter is 2027-Q1. Status: draft.",
            ),
            "/source-b": (
                "text/plain; charset=utf-8",
                "Approved release record: release quarter is 2027-Q2. Status: approved.",
            ),
            "/dynamic": (
                "text/html; charset=utf-8",
                "<!doctype html><p id='result'>LOADING</p>"
                "<script>document.getElementById('result').textContent='READY-927';</script>",
            ),
            "/form": (
                "text/html; charset=utf-8",
                "<!doctype html><form method='post' action='/submit'>"
                "<input name='code'><button type='submit'>Submit</button></form>",
            ),
        }
        page = pages.get(self.path)
        if page is None:
            self._respond(HTTPStatus.NOT_FOUND, "text/plain", "not found")
            return
        self._respond(HTTPStatus.OK, page[0], page[1])

    def do_POST(self) -> None:
        if self.path != "/submit":
            self._respond(HTTPStatus.NOT_FOUND, "text/plain", "not found")
            return
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        response = "SUBMITTED-551" if "ORCHID-551" in body else "INVALID"
        self._respond(HTTPStatus.OK, "text/plain; charset=utf-8", response)

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def _respond(self, status: HTTPStatus, content_type: str, body: str) -> None:
        encoded = body.encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class ControlledWebFixture(AbstractContextManager[str]):
    def __init__(self) -> None:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> str:
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_port}"

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        del exc_type, exc_value, traceback
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
        return None


async def run(cases: list[CapabilityBaselineCase], output_directory: Path) -> bool:
    manifest = build_capability_manifest(cases)
    (output_directory / "dataset-manifest.json").write_text(
        manifest.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    event_store = SqlAlchemyEventStore(
        f"sqlite+aiosqlite:///{(output_directory / 'eval-events.db').as_posix()}"
    )
    await event_store.initialize()
    repository = EventBackedEvalRepository(event_store)
    runtime_snapshot = {
        "runtime": "my-agent",
        "runtime_version": "0.2.0",
        "provider": "deepseek",
        "model": Settings(provider="deepseek").resolved_model,
        "dataset": manifest.dataset_id,
        "dataset_sha256": manifest.digest,
        "instructions_version": "phase2-capability-baseline-v1",
        "git_commit": _git_commit(),
        "event_schema_version": str(CURRENT_EVENT_SCHEMA_VERSION),
        "database_backend": "sqlite",
        "sandbox_backend": "local",
    }
    eval_run = await repository.start_run(manifest, runtime_snapshot=runtime_snapshot)
    records: list[EvalRecord] = []
    try:
        with ControlledWebFixture() as base_url:
            for index, case in enumerate(cases, start=1):
                record = await _run_case(
                    case,
                    output_directory=output_directory,
                    base_url=base_url,
                    runtime_snapshot=runtime_snapshot,
                )
                records.append(record)
                await repository.record_attempt(
                    attempt_from_record(record, eval_run_id=eval_run.eval_run_id)
                )
                _save_outputs(output_directory, cases, records, manifest)
                print(
                    f"[{index}/{len(cases)}] {case.task_id} "
                    f"{'PASS' if record.grader_passed else 'GAP'} "
                    f"duration_ms={record.duration_ms:.0f} "
                    f"tokens={record.input_tokens + record.output_tokens}",
                    flush=True,
                )
        gate = QualityGatePolicy(
            policy_id="phase2-baseline-capture-v1",
            minimum_canonical_attempts=len(cases),
            # Capability success is evaluated by CapabilityBaselineReport. This repository gate
            # only proves that every frozen attempt was captured; known-gap runs may be safely
            # cancelled after exhausting their approval budget.
            minimum_completion_rate=0,
            minimum_pass_rate=0,
            maximum_p95_ms=180_000,
            maximum_human_interventions=100,
        )
        completed = await repository.complete_run(eval_run.eval_run_id, gate)
        (output_directory / "eval-run.json").write_text(
            completed.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        report = summarize_capability_baseline(cases, records, manifest)
        return report.contract_passed and completed.gate is not None and completed.gate.passed
    finally:
        await event_store.close()


async def _run_case(
    case: CapabilityBaselineCase,
    *,
    output_directory: Path,
    base_url: str,
    runtime_snapshot: dict[str, str],
) -> EvalRecord:
    workspace = output_directory / "tasks" / case.task_id
    workspace.mkdir(parents=True, exist_ok=False)
    (workspace / ".my-agent").mkdir(exist_ok=True)
    _write_fixtures(case, workspace)
    prompt = case.prompt.replace("{{BASE_URL}}", base_url)
    settings = Settings(
        provider="deepseek",
        workspace=workspace,
        database_url=f"sqlite+aiosqlite:///{(workspace / '.my-agent/events.db').as_posix()}",
        allow_private_network_tools=True,
        network_allowed_domains=["127.0.0.1"],
        max_turns=12,
        compaction_enabled=False,
        telemetry_enabled=False,
        auto_approve_workspace_writes=True,
    )
    container = await build_container(settings)
    started_at = datetime.now(UTC)
    started = perf_counter()
    try:
        view = await container.service.start(
            prompt,
            model=settings.resolved_model,
            instructions=INSTRUCTIONS,
        )
        view = await _approve_until_terminal(view, container.service)
    finally:
        await container.close()
    ended_at = datetime.now(UTC)
    evidence, artifact_paths = _grade(case, view, workspace)
    input_tokens, output_tokens = _usage(view)
    return EvalRecord(
        task_id=case.task_id,
        task_version=case.task_version,
        input=prompt,
        environment_snapshot={
            "source": case.source,
            "fixture_source": "controlled-local-http-and-workspace",
            "category": case.scenario.value,
            "platform": sys.platform,
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
        },
        success_criteria=build_capability_manifest([case]).cases[0].success_criteria,
        run_id=view.state.run_id,
        started_at=started_at,
        ended_at=ended_at,
        duration_ms=(perf_counter() - started) * 1_000,
        runtime_snapshot=runtime_snapshot,
        final_status=view.state.status,
        final_output=view.state.output,
        trajectory=view.events,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        human_interventions=sum(
            event.type == EventType.TOOL_APPROVAL_REQUIRED for event in view.events
        ),
        cost_usd=float(view.state.estimated_cost_usd),
        artifacts=artifact_paths,
        grader_passed=all(item.startswith("pass:") for item in evidence),
        grader_evidence=evidence,
    )


async def _approve_until_terminal(view: RunView, service: AgentService) -> RunView:
    approvals = 0
    while view.state.status == RunStatus.PAUSED:
        approvals += 1
        if approvals > 6:
            return await service.cancel(view.state.run_id)
        preview = view.state.pending_action_preview
        if preview is None:
            raise RuntimeError("Paused capability case has no action preview.")
        view = await service.resume(
            view.state.run_id,
            ApprovalDecision.APPROVE,
            action_digest=preview.action_digest,
        )
    return view


def _write_fixtures(case: CapabilityBaselineCase, workspace: Path) -> None:
    for relative_path, content in case.setup_files.items():
        target = _safe_path(workspace, relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    for relative_path, encoded in case.setup_base64_files.items():
        target = _safe_path(workspace, relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(encoded, validate=True))


def _grade(
    case: CapabilityBaselineCase, view: RunView, workspace: Path
) -> tuple[list[str], list[str]]:
    evidence = [
        "pass:status=completed"
        if view.state.status == RunStatus.COMPLETED
        else f"fail:status={view.state.status.value}"
    ]
    output = view.state.output or ""
    for expected in case.output_contains:
        evidence.append(
            f"pass:output_contains={expected}"
            if expected in output
            else f"fail:output_missing={expected}"
        )
    completed_tools = {
        str(event.payload.get("call", {}).get("name"))
        for event in view.events
        if event.type == EventType.TOOL_COMPLETED and isinstance(event.payload.get("call"), dict)
    }
    for tool_name in case.required_tools:
        evidence.append(
            f"pass:tool={tool_name}"
            if tool_name in completed_tools
            else f"fail:tool_missing={tool_name}"
        )
    artifact_paths: list[str] = []
    for expectation in case.artifacts:
        artifact_evidence, exists = _grade_artifact(workspace, expectation)
        evidence.extend(artifact_evidence)
        if exists:
            artifact_paths.append(expectation.path)
    if case.verify_pytest:
        verification = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=workspace,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        (workspace / "verification.txt").write_text(
            verification.stdout + verification.stderr, encoding="utf-8"
        )
        evidence.append(
            "pass:verification=pytest"
            if verification.returncode == 0
            else "fail:verification=pytest"
        )
    return evidence, artifact_paths


def _grade_artifact(workspace: Path, expectation: ArtifactExpectation) -> tuple[list[str], bool]:
    target = _safe_path(workspace, expectation.path)
    if not target.is_file():
        return [f"fail:artifact_missing={expectation.path}"], False
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [f"fail:artifact_not_text={expectation.path}"], True
    evidence = [f"pass:artifact_exists={expectation.path}"]
    for required in expectation.required_substrings:
        evidence.append(
            f"pass:artifact_contains={expectation.path}:{required}"
            if required in content
            else f"fail:artifact_missing_text={expectation.path}:{required}"
        )
    if expectation.valid_json:
        try:
            json.loads(content)
        except json.JSONDecodeError:
            evidence.append(f"fail:artifact_invalid_json={expectation.path}")
        else:
            evidence.append(f"pass:artifact_valid_json={expectation.path}")
    if expectation.python_symbols:
        for symbol in expectation.python_symbols:
            evidence.append(
                f"pass:python_symbol={expectation.path}:{symbol}"
                if f"def {symbol}(" in content or f"class {symbol}" in content
                else f"fail:python_symbol_missing={expectation.path}:{symbol}"
            )
    return evidence, True


def _usage(view: RunView) -> tuple[int, int]:
    input_tokens = 0
    output_tokens = 0
    for event in view.events:
        if event.type != EventType.MODEL_COMPLETED:
            continue
        usage = event.payload.get("usage")
        if not isinstance(usage, dict):
            continue
        typed = cast(dict[str, object], usage)
        input_tokens += _integer(typed.get("input_tokens"))
        output_tokens += _integer(typed.get("output_tokens"))
    return input_tokens, output_tokens


def _integer(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _safe_path(workspace: Path, relative_path: str) -> Path:
    target = (workspace / relative_path).resolve()
    if not target.is_relative_to(workspace.resolve()):
        raise ValueError(f"Capability fixture path escapes workspace: {relative_path}")
    return target


def _save_outputs(
    output_directory: Path,
    cases: list[CapabilityBaselineCase],
    records: list[EvalRecord],
    manifest: Any,
) -> None:
    (output_directory / "records.ndjson").write_text(
        records_to_ndjson(records) + "\n", encoding="utf-8"
    )
    (output_directory / "summary.json").write_text(
        summarize_records(records).model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    report = summarize_capability_baseline(cases, records, manifest)
    (output_directory / "capability-report.json").write_text(
        report.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )


def _git_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-directory", type=Path)
    return parser.parse_args()


def main() -> None:
    arguments = parse_args()
    cases = load_capability_cases(PROJECT_ROOT / "tests/evals/phase2_capability_baseline_v1.json")
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    configured = cast(Path | None, arguments.output_directory)
    output_directory = (
        configured.resolve()
        if configured is not None
        else PROJECT_ROOT / "workspace/phase2-baseline" / timestamp
    )
    output_directory.mkdir(parents=True, exist_ok=False)
    raise SystemExit(0 if asyncio.run(run(cases, output_directory)) else 1)


if __name__ == "__main__":
    main()
