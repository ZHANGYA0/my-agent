"""仅包含 Phase 0B 所需确定性检查的简单 Eval runner."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from time import perf_counter
from typing import cast

from my_agent.application.service import RunView
from my_agent.domain.events import EventType
from my_agent.evals.models import DeterministicEvalCase, EvalRecord, EvalSummary

type EvalExecution = Callable[[str], Awaitable[RunView]]


class DeterministicEvalRunner:
    """执行任务并检查最终状态、精确输出和必需事件."""

    def __init__(self, execute: EvalExecution, *, runtime_snapshot: dict[str, str]) -> None:
        self._execute = execute
        self._runtime_snapshot = dict(runtime_snapshot)

    async def run(self, case: DeterministicEvalCase) -> EvalRecord:
        started_at = datetime.now(UTC)
        started = perf_counter()
        view = await self._execute(case.input)
        ended_at = datetime.now(UTC)
        duration_ms = (perf_counter() - started) * 1_000

        event_types = {event.type for event in view.events}
        evidence = [
            f"status:{view.state.status.value}=={case.expected_status.value}",
            f"output_exact:{view.state.output == case.expected_output}",
        ]
        missing_events = [
            event_type for event_type in case.required_events if event_type not in event_types
        ]
        evidence.append(
            "required_events:" + ("ok" if not missing_events else ",".join(missing_events))
        )

        input_tokens = 0
        output_tokens = 0
        for event in view.events:
            if event.type != EventType.MODEL_COMPLETED:
                continue
            usage = event.payload.get("usage", {})
            if isinstance(usage, dict):
                typed_usage = cast(dict[str, object], usage)
                input_tokens += _as_non_negative_int(typed_usage.get("input_tokens"))
                output_tokens += _as_non_negative_int(typed_usage.get("output_tokens"))

        passed = (
            view.state.status == case.expected_status
            and view.state.completion != "handoff"
            and view.state.output == case.expected_output
            and not missing_events
        )
        return EvalRecord(
            task_id=case.task_id,
            task_version=case.task_version,
            input=case.input,
            environment_snapshot={"source": case.source},
            success_criteria=[
                f"status={case.expected_status.value}",
                f"output={case.expected_output}",
                *[f"event={event.value}" for event in case.required_events],
            ],
            run_id=view.state.run_id,
            started_at=started_at,
            ended_at=ended_at,
            duration_ms=duration_ms,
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
            grader_passed=passed,
            grader_evidence=evidence,
        )

    async def run_all(self, cases: Sequence[DeterministicEvalCase]) -> list[EvalRecord]:
        """按固定顺序运行, 避免首版 runner 引入并发环境干扰."""

        return [await self.run(case) for case in cases]


def records_to_ndjson(records: Sequence[EvalRecord]) -> str:
    """导出自包含记录; 存储介质和 Repository 留到 Phase 1."""

    return "\n".join(record.model_dump_json() for record in records)


def summarize_records(records: Sequence[EvalRecord]) -> EvalSummary:
    """汇总全部尝试, 不删除失败项或延迟异常值."""

    durations = sorted(record.duration_ms for record in records)
    statuses: dict[str, int] = {}
    for record in records:
        status = record.final_status.value
        statuses[status] = statuses.get(status, 0) + 1
    passed = sum(record.grader_passed for record in records)
    return EvalSummary(
        attempts=len(records),
        passed=passed,
        pass_rate=passed / len(records) if records else 0,
        duration_p50_ms=_percentile(durations, 0.50),
        duration_p95_ms=_percentile(durations, 0.95),
        input_tokens=sum(record.input_tokens for record in records),
        output_tokens=sum(record.output_tokens for record in records),
        human_interventions=sum(record.human_interventions for record in records),
        status_counts=statuses,
    )


def _as_non_negative_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _percentile(sorted_values: Sequence[float], percentile: float) -> float:
    if not sorted_values:
        return 0
    index = (len(sorted_values) - 1) * percentile
    lower = int(index)
    upper = min(lower + 1, len(sorted_values) - 1)
    fraction = index - lower
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * fraction
