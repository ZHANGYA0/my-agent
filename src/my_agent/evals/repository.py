"""把评测结果记录为事件; 数据库中的评测表只是查询投影。"""

from __future__ import annotations

from uuid import UUID, uuid4

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.evals.models import EvalRecord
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


def _allowlisted_snapshot(snapshot: dict[str, str], allowed: frozenset[str]) -> dict[str, str]:
    """只持久化已知非凭据配置; 未知字段默认丢弃。"""

    return {key: value for key, value in snapshot.items() if key in allowed}
