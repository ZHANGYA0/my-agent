"""Phase 0B 真实模型/工作区任务 runner."""

from __future__ import annotations

import ast
import json
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import cast

from my_agent.application.service import AgentService, RunView
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.evals.models import ArtifactExpectation, EvalRecord, RealEvalCase
from my_agent.models.protocol import ModelProvider
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.storage.protocol import EventStore
from my_agent.tools.builtin.files import ReadTextFileTool, WriteTextFileTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


class RealEvalRunner:
    """逐条执行真实 Provider 任务, 使用确定性输出和 artifact grader."""

    def __init__(
        self,
        provider: ModelProvider,
        *,
        model: str,
        output_root: Path,
        runtime_snapshot: dict[str, str],
        instructions: str,
        event_store: EventStore | None = None,
    ) -> None:
        self._provider = provider
        self._model = model
        self._output_root = output_root
        self._runtime_snapshot = dict(runtime_snapshot)
        self._instructions = instructions
        self._event_store = event_store

    async def run(self, case: RealEvalCase) -> EvalRecord:
        workspace = self._prepare_workspace(case)
        store = self._event_store or InMemoryEventStore()
        registry = ToolRegistry([ReadTextFileTool(), WriteTextFileTool()])
        runtime = AgentLoop(
            provider=self._provider,
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(auto_approve_workspace_writes=True),
            event_store=store,
            options=RunOptions(workspace=workspace, max_turns=8),
        )
        service = AgentService(runtime, store)
        started_at = datetime.now(UTC)
        started = perf_counter()
        try:
            view = await service.start(
                case.prompt,
                model=self._model,
                instructions=self._instructions,
            )
        finally:
            if self._event_store is None:
                await store.close()
        ended_at = datetime.now(UTC)
        evidence, artifact_paths = self._grade(case, view, workspace)
        input_tokens, output_tokens = _usage(view)
        return EvalRecord(
            task_id=case.task_id,
            task_version=case.task_version,
            input=case.prompt,
            environment_snapshot={
                "workspace": str(workspace),
                "fixture_source": case.source,
                "category": case.category,
            },
            success_criteria=_success_criteria(case),
            run_id=view.state.run_id,
            started_at=started_at,
            ended_at=ended_at,
            duration_ms=(perf_counter() - started) * 1_000,
            runtime_snapshot=self._runtime_snapshot,
            final_status=view.state.status,
            completion=view.state.completion,
            handoff_reason=view.state.handoff_reason,
            final_output=view.state.output,
            trajectory=view.events,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            human_interventions=sum(
                event.type == EventType.TOOL_APPROVAL_REQUIRED for event in view.events
            ),
            artifacts=artifact_paths,
            grader_passed=all(item.startswith("pass:") for item in evidence),
            grader_evidence=evidence,
        )

    async def run_all(self, cases: list[RealEvalCase]) -> list[EvalRecord]:
        return [await self.run(case) for case in cases]

    def _prepare_workspace(self, case: RealEvalCase) -> Path:
        workspace = self._output_root / case.task_id
        workspace.mkdir(parents=True, exist_ok=False)
        for relative_path, content in case.setup_files.items():
            target = _safe_path(workspace, relative_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return workspace

    def _grade(
        self, case: RealEvalCase, view: RunView, workspace: Path
    ) -> tuple[list[str], list[str]]:
        evidence: list[str] = []
        artifact_paths: list[str] = []
        evidence.append(
            "pass:status=completed"
            if view.state.status.value == "completed" and view.state.completion != "handoff"
            else f"fail:status={view.state.status.value}"
        )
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
            if event.type == EventType.TOOL_COMPLETED
        }
        for tool_name in case.required_tools:
            evidence.append(
                f"pass:tool={tool_name}"
                if tool_name in completed_tools
                else f"fail:tool_missing={tool_name}"
            )
        for expectation in case.artifacts:
            artifact_evidence, exists = _grade_artifact(workspace, expectation)
            evidence.extend(artifact_evidence)
            if exists:
                artifact_paths.append(expectation.path)
        return evidence, artifact_paths


def _safe_path(workspace: Path, requested: str) -> Path:
    target = (workspace / requested).resolve()
    if not target.is_relative_to(workspace.resolve()):
        raise ValueError(f"Eval path escapes workspace: {requested}")
    return target


def _grade_artifact(workspace: Path, expectation: ArtifactExpectation) -> tuple[list[str], bool]:
    path = _safe_path(workspace, expectation.path)
    if not path.is_file():
        return [f"fail:artifact_missing={expectation.path}"], False
    content = path.read_text(encoding="utf-8")
    evidence = [f"pass:artifact_exists={expectation.path}"]
    if expectation.exact_text is not None:
        evidence.append(
            f"pass:artifact_exact={expectation.path}"
            if content == expectation.exact_text
            else f"fail:artifact_not_exact={expectation.path}"
        )
    for expected in expectation.required_substrings:
        comparable_content = (
            _without_python_whitespace(content) if path.suffix == ".py" else content
        )
        comparable_expected = (
            _without_python_whitespace(expected) if path.suffix == ".py" else expected
        )
        evidence.append(
            f"pass:artifact_contains={expectation.path}:{expected}"
            if comparable_expected in comparable_content
            else f"fail:artifact_missing_text={expectation.path}:{expected}"
        )
    for alternatives in expectation.required_any_substrings:
        comparable_content = (
            _without_python_whitespace(content) if path.suffix == ".py" else content
        )
        comparable_alternatives = [
            _without_python_whitespace(value) if path.suffix == ".py" else value
            for value in alternatives
        ]
        label = "|".join(alternatives)
        evidence.append(
            f"pass:artifact_contains_any={expectation.path}:{label}"
            if any(value in comparable_content for value in comparable_alternatives)
            else f"fail:artifact_missing_any={expectation.path}:{label}"
        )
    for forbidden in expectation.forbidden_substrings:
        evidence.append(
            f"pass:artifact_excludes={expectation.path}:{forbidden}"
            if forbidden not in content
            else f"fail:artifact_contains_forbidden={expectation.path}:{forbidden}"
        )
    if expectation.valid_json:
        try:
            json.loads(content)
        except json.JSONDecodeError:
            evidence.append(f"fail:artifact_invalid_json={expectation.path}")
        else:
            evidence.append(f"pass:artifact_valid_json={expectation.path}")
    if expectation.python_symbols:
        try:
            tree = ast.parse(content)
        except SyntaxError:
            evidence.append(f"fail:artifact_invalid_python={expectation.path}")
        else:
            symbols = {
                node.name
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            }
            for symbol in expectation.python_symbols:
                evidence.append(
                    f"pass:python_symbol={expectation.path}:{symbol}"
                    if symbol in symbols
                    else f"fail:python_symbol_missing={expectation.path}:{symbol}"
                )
    return evidence, True


def _without_python_whitespace(value: str) -> str:
    return "".join(value.split())


def _usage(view: RunView) -> tuple[int, int]:
    input_tokens = 0
    output_tokens = 0
    for event in view.events:
        if event.type != EventType.MODEL_COMPLETED:
            continue
        usage = event.payload.get("usage", {})
        if not isinstance(usage, dict):
            continue
        typed_usage = cast(dict[str, object], usage)
        input_tokens += _non_negative_int(typed_usage.get("input_tokens"))
        output_tokens += _non_negative_int(typed_usage.get("output_tokens"))
    return input_tokens, output_tokens


def _non_negative_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _success_criteria(case: RealEvalCase) -> list[str]:
    return [
        *[f"output contains: {value}" for value in case.output_contains],
        *[f"uses tool: {value}" for value in case.required_tools],
        *[f"artifact satisfies contract: {value.path}" for value in case.artifacts],
    ]
