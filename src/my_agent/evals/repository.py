"""把评测结果记录为事件; 数据库中的评测表只是查询投影。"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID, uuid4

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.evals.gate import evaluate_quality_gate
from my_agent.evals.models import (
    EvalAttempt,
    EvalDatasetManifest,
    EvalRecord,
    EvalRunProjection,
    QualityGatePolicy,
    QualityGateResult,
)
from my_agent.storage.protocol import EventStore

_RUNTIME_SNAPSHOT_KEYS = frozenset(
    {
        "runtime",
        "runtime_version",
        "provider",
        "model",
        "dataset",
        "dataset_sha256",
        "instructions_version",
        "suite",
        "max_turns",
        "tools",
        "context_policy_version",
        "tool_catalog_version",
        "router_catalog_version",
        "pricing_version",
        "python_version",
        "git_commit",
        "event_schema_version",
        "sandbox_backend",
        "database_backend",
    }
)
_ENVIRONMENT_SNAPSHOT_KEYS = frozenset(
    {"source", "fixture_source", "category", "platform", "python_version"}
)


class EventBackedEvalRecorder:
    """以一个控制 Run 写入最小、脱敏的 EvalRecord 事实。"""

    def __init__(self, event_store: EventStore) -> None:
        self._event_store = event_store

    async def record(self, record: EvalRecord, *, run_id: UUID | None = None) -> AgentEvent:
        control_run_id = run_id or uuid4()
        await self._event_store.append(
            control_run_id,
            EventType.RUN_STARTED,
            {
                "input": "",
                "instructions": "",
                "model": "eval-recorder",
                "operation": "eval_record",
            },
            expected_sequence=0,
            conversation_id=control_run_id,
            sensitivity=SensitivityLevel.INTERNAL,
        )
        event = await self._event_store.append(
            control_run_id,
            EventType.EVAL_RECORDED,
            {
                "record_id": str(record.record_id),
                "attempt_id": str(record.attempt_id),
                "task_id": record.task_id,
                "task_version": record.task_version,
                "source_run_id": str(record.run_id),
                "final_status": record.final_status.value,
                "grader_passed": record.grader_passed,
                "duration_ms": record.duration_ms,
                "input_tokens": record.input_tokens,
                "output_tokens": record.output_tokens,
                "cost_usd": record.cost_usd,
                "runtime_snapshot": _allowlisted_snapshot(
                    record.runtime_snapshot, _RUNTIME_SNAPSHOT_KEYS
                ),
                "environment_snapshot": _allowlisted_snapshot(
                    record.environment_snapshot, _ENVIRONMENT_SNAPSHOT_KEYS
                ),
                "grader_evidence": record.grader_evidence,
                "artifacts": record.artifacts,
            },
            expected_sequence=1,
            conversation_id=control_run_id,
            sensitivity=SensitivityLevel.INTERNAL,
        )
        await self._event_store.append(
            control_run_id,
            EventType.RUN_COMPLETED,
            {"output": ""},
            expected_sequence=2,
            conversation_id=control_run_id,
            sensitivity=SensitivityLevel.INTERNAL,
        )
        return event


class EventBackedEvalRepository:
    """Dataset、Run、Attempt 和 Gate 都记录在一个 append-only 控制 Run 中。"""

    def __init__(self, event_store: EventStore) -> None:
        self._event_store = event_store

    async def start_run(
        self,
        dataset: EvalDatasetManifest,
        *,
        runtime_snapshot: dict[str, str],
        eval_run_id: UUID | None = None,
    ) -> EvalRunProjection:
        await self._validate_dataset_identity(dataset)
        run_id = eval_run_id or uuid4()
        started = await self._event_store.append(
            run_id,
            EventType.RUN_STARTED,
            {
                "input": "",
                "instructions": "",
                "model": "eval-repository",
                "operation": "eval_run",
            },
            expected_sequence=0,
            conversation_id=run_id,
            sensitivity=SensitivityLevel.INTERNAL,
        )
        await self._event_store.append(
            run_id,
            EventType.EVAL_DATASET_FROZEN,
            {
                "dataset_id": dataset.dataset_id,
                "dataset_version": dataset.dataset_version,
                "dataset_sha256": dataset.digest,
                "kind": dataset.kind.value,
                "case_count": len(dataset.cases),
                "cases": [
                    {
                        "task_id": case.task_id,
                        "task_version": case.task_version,
                        "content_sha256": case.content_sha256,
                        "category": case.category,
                        "sensitivity": case.sensitivity.value,
                    }
                    for case in dataset.cases
                ],
                "manifest_schema_version": dataset.schema_version,
                "migrated_from": dataset.migrated_from,
            },
            expected_sequence=1,
            conversation_id=run_id,
            sensitivity=SensitivityLevel.INTERNAL,
        )
        await self._event_store.append(
            run_id,
            EventType.EVAL_RUN_STARTED,
            {
                "eval_run_id": str(run_id),
                "dataset_id": dataset.dataset_id,
                "dataset_version": dataset.dataset_version,
                "dataset_sha256": dataset.digest,
                "runtime_snapshot": _allowlisted_snapshot(runtime_snapshot, _RUNTIME_SNAPSHOT_KEYS),
            },
            expected_sequence=2,
            conversation_id=run_id,
            sensitivity=SensitivityLevel.INTERNAL,
        )
        return EvalRunProjection(
            eval_run_id=run_id,
            dataset_id=dataset.dataset_id,
            dataset_version=dataset.dataset_version,
            dataset_sha256=dataset.digest,
            runtime_snapshot=_allowlisted_snapshot(runtime_snapshot, _RUNTIME_SNAPSHOT_KEYS),
            started_at=started.occurred_at,
        )

    async def record_attempt(self, attempt: EvalAttempt) -> AgentEvent:
        events = await self._event_store.load(attempt.eval_run_id)
        if not events:
            raise KeyError(f"Eval run {attempt.eval_run_id} was not found.")
        if any(event.type == EventType.EVAL_RUN_COMPLETED for event in events):
            raise ValueError("Completed Eval runs are immutable.")
        recorded_attempts = [
            _attempt_from_event(event)
            for event in events
            if event.type == EventType.EVAL_ATTEMPT_RECORDED
        ]
        if any(item.attempt_id == attempt.attempt_id for item in recorded_attempts):
            raise ValueError("attempt_id has already been recorded.")
        frozen = next(
            (event for event in events if event.type == EventType.EVAL_DATASET_FROZEN), None
        )
        if frozen is None or not _dataset_contains(frozen.payload, attempt):
            raise ValueError("Attempt task/version is not in the frozen Dataset.")
        if attempt.retry_of_attempt_id is not None:
            parent = next(
                (
                    item
                    for item in recorded_attempts
                    if item.attempt_id == attempt.retry_of_attempt_id
                ),
                None,
            )
            if parent is None:
                raise ValueError("retry_of_attempt_id was not recorded in this Eval run.")
            if (parent.task_id, parent.task_version) != (
                attempt.task_id,
                attempt.task_version,
            ):
                raise ValueError("A retry must keep the same task ID and version.")
        latest = events[-1]
        return await self._event_store.append(
            attempt.eval_run_id,
            EventType.EVAL_ATTEMPT_RECORDED,
            {"attempt": attempt.model_dump(mode="json")},
            expected_sequence=latest.sequence,
            conversation_id=attempt.eval_run_id,
            parent_event_id=latest.id,
            sensitivity=SensitivityLevel.INTERNAL,
        )

    async def complete_run(
        self,
        eval_run_id: UUID,
        policy: QualityGatePolicy,
    ) -> EvalRunProjection:
        view = await self.get_run(eval_run_id)
        if view.completed_at is not None:
            raise ValueError("Completed Eval runs are immutable.")
        result = evaluate_quality_gate(eval_run_id, view.attempts, policy)
        latest = await self._event_store.load_latest(eval_run_id)
        if latest is None:
            raise KeyError(f"Eval run {eval_run_id} was not found.")
        gate_event = await self._event_store.append(
            eval_run_id,
            EventType.EVAL_GATE_EVALUATED,
            {"gate": result.model_dump(mode="json")},
            expected_sequence=latest.sequence,
            conversation_id=eval_run_id,
            parent_event_id=latest.id,
            sensitivity=SensitivityLevel.INTERNAL,
        )
        completed = await self._event_store.append(
            eval_run_id,
            EventType.EVAL_RUN_COMPLETED,
            {
                "eval_run_id": str(eval_run_id),
                "passed": result.passed,
                "canonical_attempts": result.metrics.canonical_attempts,
                "blocking_reasons": result.blocking_reasons,
            },
            expected_sequence=gate_event.sequence,
            conversation_id=eval_run_id,
            parent_event_id=gate_event.id,
            sensitivity=SensitivityLevel.INTERNAL,
        )
        await self._event_store.append(
            eval_run_id,
            EventType.RUN_COMPLETED,
            {"output": ""},
            expected_sequence=completed.sequence,
            conversation_id=eval_run_id,
            parent_event_id=completed.id,
            sensitivity=SensitivityLevel.INTERNAL,
        )
        return await self.get_run(eval_run_id)

    async def get_run(self, eval_run_id: UUID) -> EvalRunProjection:
        events = await self._event_store.load(eval_run_id)
        if not events:
            raise KeyError(f"Eval run {eval_run_id} was not found.")
        started = next(
            (event for event in events if event.type == EventType.EVAL_RUN_STARTED), None
        )
        frozen = next(
            (event for event in events if event.type == EventType.EVAL_DATASET_FROZEN), None
        )
        if started is None or frozen is None:
            raise ValueError("Eval run lifecycle is incomplete.")
        runtime_snapshot = started.payload.get("runtime_snapshot", {})
        if not isinstance(runtime_snapshot, dict):
            raise ValueError("Eval run runtime snapshot is invalid.")
        completed = next(
            (event for event in events if event.type == EventType.EVAL_RUN_COMPLETED), None
        )
        gate_event = next(
            (event for event in events if event.type == EventType.EVAL_GATE_EVALUATED), None
        )
        gate_payload = gate_event.payload.get("gate") if gate_event is not None else None
        return EvalRunProjection(
            eval_run_id=eval_run_id,
            dataset_id=str(frozen.payload["dataset_id"]),
            dataset_version=int(frozen.payload["dataset_version"]),
            dataset_sha256=str(frozen.payload["dataset_sha256"]),
            runtime_snapshot={
                str(key): str(value)
                for key, value in cast(dict[str, Any], runtime_snapshot).items()
            },
            started_at=started.occurred_at,
            completed_at=completed.occurred_at if completed is not None else None,
            attempts=[
                _attempt_from_event(event)
                for event in events
                if event.type == EventType.EVAL_ATTEMPT_RECORDED
            ],
            gate=_gate_from_payload(gate_payload),
        )

    async def _validate_dataset_identity(self, dataset: EvalDatasetManifest) -> None:
        events = await self._event_store.load_all()
        for event in events:
            if event.type != EventType.EVAL_DATASET_FROZEN:
                continue
            if (
                event.payload.get("dataset_id") == dataset.dataset_id
                and event.payload.get("dataset_version") == dataset.dataset_version
                and event.payload.get("dataset_sha256") != dataset.digest
            ):
                raise ValueError("A frozen Dataset version cannot be changed in place.")


def _attempt_from_event(event: AgentEvent) -> EvalAttempt:
    return EvalAttempt.model_validate(event.payload["attempt"])


def _gate_from_payload(value: object) -> QualityGateResult | None:
    return QualityGateResult.model_validate(value) if value is not None else None


def _dataset_contains(payload: dict[str, Any], attempt: EvalAttempt) -> bool:
    raw_cases = payload.get("cases", [])
    if not isinstance(raw_cases, list):
        return False
    for raw_case in cast(list[object], raw_cases):
        if not isinstance(raw_case, dict):
            continue
        case = cast(dict[str, Any], raw_case)
        if (
            case.get("task_id") == attempt.task_id
            and case.get("task_version") == attempt.task_version
        ):
            return True
    return False


def _allowlisted_snapshot(snapshot: dict[str, str], allowed: frozenset[str]) -> dict[str, str]:
    """只持久化已知非凭据配置; 未知字段默认丢弃。"""

    return {key: value for key, value in snapshot.items() if key in allowed}
