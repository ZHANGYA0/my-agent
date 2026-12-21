"""Run-local plan service, using the existing event store and optimistic sequence guard."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from my_agent.context.planning import current_plan_view, plan_item
from my_agent.context.protocol import TokenEstimator
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import RunState, RunStatus, ToolCall
from my_agent.domain.planning import PlanSnapshot, PlanUpdate, canonical_json, check_transition
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.protocol import ConcurrencyError, EventStore
from my_agent.storage.state_view import RuntimeStateReader
from my_agent.tools.builtin.planning import planning_policy


@dataclass(frozen=True)
class PlanOutcome:
    output: dict[str, Any]
    event: AgentEvent | None = None
    error_code: str | None = None


class PlanService:
    def __init__(
        self, store: EventStore, estimator: TokenEstimator, now: Callable[[], datetime]
    ) -> None:
        self._store = store
        self._reader = RuntimeStateReader(store)
        self._estimator = estimator
        self._now = now

    async def read_current_plan(self, run_id: UUID) -> dict[str, object]:
        """Internal API; callers supply trusted identity, never a model tool argument."""
        events = await self._reader.load(run_id)
        if not events:
            raise KeyError(f"Run {run_id} was not found.")
        state = reduce_run(events, run_id=run_id)
        return current_plan_view(state)

    @staticmethod
    def error(state: RunState, code: str, message: str) -> PlanOutcome:
        return PlanOutcome(
            output={"error_code": code, "message": message, **current_plan_view(state)},
            error_code=code,
        )

    async def update(self, run_id: UUID, call: ToolCall, lock: asyncio.Lock) -> PlanOutcome:
        """The lock is shared with Runtime writes; CAS detects other processes too."""
        digest = hashlib.sha256(canonical_json(call.arguments).encode()).hexdigest()
        async with lock:
            for _ in range(4):
                events = await self._reader.load(run_id)
                state = reduce_run(events, run_id=run_id)
                if (
                    state.status != RunStatus.RUNNING
                    or state.execution_phase == "summary_only"
                    or state.task_planning_policy != planning_policy()
                ):
                    return self.error(
                        state, "plan_not_active", "Planning is not active for this Run."
                    )
                previous = next(
                    (
                        e
                        for e in events
                        if e.type == EventType.PLAN_UPDATED
                        and e.payload["call"]["call_id"] == call.call_id
                    ),
                    None,
                )
                if previous:
                    if previous.payload["arguments_sha256"] != digest:
                        return self.error(
                            state,
                            "idempotency_conflict",
                            "The committed call has different arguments.",
                        )
                    # Commit already happened, even if its tool result was never persisted.
                    return PlanOutcome(
                        output={
                            "exists": True,
                            "changed": True,
                            "revision": previous.payload["plan"]["revision"],
                            "plan": previous.payload["plan"],
                            "event_id": str(previous.id),
                        }
                    )
                if (
                    state.budget
                    and state.budget.deadline_at
                    and self._now() >= state.budget.deadline_at
                ):
                    return self.error(state, "deadline_exhausted", "Original Run deadline reached.")
                started = any(
                    e.type == EventType.TOOL_STARTED
                    and e.payload.get("call") == call.model_dump(mode="json")
                    for e in events
                )
                finished = any(
                    e.type in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED}
                    and e.payload.get("call", {}).get("call_id") == call.call_id
                    for e in events
                )
                if not started or finished:
                    return self.error(
                        state,
                        "plan_call_not_active",
                        "A new plan write requires its active Runtime call.",
                    )
                try:
                    update = PlanUpdate.model_validate(call.arguments)
                except ValidationError as exc:
                    messages = [str(error["msg"]) for error in exc.errors(include_input=False)[:3]]
                    return self.error(state, "invalid_arguments", "; ".join(messages))
                revision = state.plan.revision if state.plan else 0
                if update.expected_revision != revision:
                    return self.error(state, "revision_conflict", "Use the current plan revision.")
                try:
                    check_transition(state.plan, update)
                except ValueError as exc:
                    return self.error(state, "invalid_transition", str(exc))
                if state.plan and state.plan.same_content(update):
                    return PlanOutcome(output={"changed": False, **current_plan_view(state)})
                snapshot = PlanSnapshot(
                    revision=revision + 1,
                    objective=update.objective,
                    steps=update.steps,
                    updated_sequence=state.last_sequence + 1,
                )
                candidate = state.model_copy(update={"plan": snapshot})
                if self._estimator.estimate_items([plan_item(candidate)]) > 2048:
                    return self.error(
                        state, "plan_too_large", "Plan view exceeds 2048 estimated tokens."
                    )
                # The snapshot itself (including revision/sequence) also has a byte bound.
                if len(canonical_json(current_plan_view(candidate)).encode()) > 24576:
                    return self.error(state, "plan_too_large", "Plan view exceeds 24 KiB.")
                try:
                    event = await self._store.append(
                        run_id,
                        EventType.PLAN_UPDATED,
                        {
                            "call": call.model_dump(mode="json"),
                            "arguments_sha256": digest,
                            "update": update.model_dump(mode="json"),
                            "plan": snapshot.model_dump(mode="json"),
                        },
                        expected_sequence=state.last_sequence,
                        conversation_id=state.conversation_id,
                    )
                except ConcurrencyError:
                    # Re-evaluate lifecycle, version and idempotency, not just the sequence.
                    continue
                return PlanOutcome(
                    output={
                        "changed": True,
                        **current_plan_view(candidate),
                        "event_id": str(event.id),
                    },
                    event=event,
                )
        raise ConcurrencyError("Plan update could not acquire a current Run revision.")
