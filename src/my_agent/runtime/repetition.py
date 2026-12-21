"""Reconstruct repetition facts exclusively from durable model/tool events."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, cast

from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import RunBudget, ToolCall

POLICY = "repetition_observation_v2"
SUMMARY_INSTRUCTION = (
    "[Harness final summary phase] Tools are disabled for this run. "
    "Reply directly from evidence already obtained and currently visible. "
    "Describe completed work, reliable conclusions, unresolved issues and information "
    "needed to continue. Do not invent results or describe unexecuted calls as executed. "
    "Archived output outside the visible context has not necessarily been read. "
    "A normal end of this summary is a handoff, not task acceptance."
)


def signature(call: ToolCall) -> str:
    canonical = json.dumps(
        [call.name, call.arguments], sort_keys=True, ensure_ascii=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass
class Streak:
    rounds: int = 0
    requests: int = 0
    results: list[AgentEvent] = field(default_factory=lambda: list[AgentEvent]())
    hints: list[str] = field(default_factory=lambda: list[str]())
    delivered: set[str] = field(default_factory=lambda: set[str]())
    last_hint_round: int = 0
    contract: str = ""

    def observation(self, key: str) -> dict[str, Any]:
        unknown = any(
            event.payload.get("execution_status") == "unknown"
            or event.payload.get("error_code")
            in {
                "execution_interrupted",
                "duplicate_execution_suppressed",
                "contract_changed_on_recovery",
            }
            for event in self.results
        )
        fingerprints = {
            (event.type, json.dumps(event.payload.get("output"), sort_keys=True))
            for event in self.results
        }
        return {
            "signature_sha256": key,
            "consecutive_rounds": self.rounds,
            "request_count": self.requests,
            "execution_count": len(self.results),
            "result_event_ids": [str(event.id) for event in self.results],
            "outputs_equal": len(fingerprints) == 1 if self.results and not unknown else None,
            "hint_index": len(self.hints) + 1,
        }


@dataclass
class Observation:
    streaks: dict[str, Streak]
    decision: AgentEvent | None
    complete: bool
    latest_hint: AgentEvent | None

    def next_hint(self, budget: RunBudget) -> dict[str, Any] | None:
        if not self.complete or self.decision is None:
            return None
        if self.latest_hint and self.latest_hint.payload["decision_turn_id"] == str(
            self.decision.id
        ):
            return None
        observations = [
            streak.observation(key)
            for key, streak in sorted(self.streaks.items())
            if streak.rounds >= budget.repeat_hint_threshold
            and (
                not streak.hints
                or streak.rounds - streak.last_hint_round >= budget.repeat_hint_interval
            )
        ]
        if not observations:
            return None
        return {
            "policy_version": POLICY,
            "decision_turn_id": str(self.decision.id),
            "through_sequence": max(e.sequence for s in self.streaks.values() for e in s.results),
            "observations": observations,
        }

    def trigger(self, calls: list[ToolCall], budget: RunBudget) -> list[str]:
        return sorted(
            {
                signature(call)
                for call in calls
                if signature(call) in self.streaks
                and len(self.streaks[signature(call)].delivered)
                >= budget.repeat_handoff_after_hints
            }
        )


def observe(events: list[AgentEvent]) -> Observation:
    results = {
        event.payload["call"]["call_id"]: event
        for event in events
        if event.type in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED, EventType.TOOL_DENIED}
        and "call" in event.payload
    }
    started = {
        event.payload["call"]["call_id"]: event
        for event in events
        if event.type == EventType.TOOL_STARTED
    }
    streaks: dict[str, Streak] = {}
    decision = None
    complete = False
    latest_hint = None
    for event in events:
        if event.type == EventType.MODEL_COMPLETED:
            for streak in streaks.values():
                streak.delivered.update(
                    set(event.payload.get("runtime_hint_ids", [])) & set(streak.hints)
                )
            calls = [ToolCall.model_validate(raw) for raw in event.payload.get("tool_calls", [])]
            if not calls:
                continue
            decision = event
            complete = all(call.call_id in results for call in calls)
            if not complete:
                # Delivery belongs to this completed response, but its tool round
                # is not yet an executed round. Preserve previous streaks for preflight.
                break
            grouped: dict[str, list[ToolCall]] = {}
            for call in calls:
                result = results[call.call_id]
                if result.payload.get("execution_status") == "not_executed":
                    continue
                begin = started.get(call.call_id)
                if begin is None:
                    continue
                contract = begin.payload.get("contract", {})
                # Only a reliable timeout while alive qualifies as expected waiting.
                if contract.get("repetition_observation") == "expected_wait":
                    try:
                        raw_output = json.loads(result.payload["output"])
                        output = (
                            cast(dict[str, Any], raw_output) if isinstance(raw_output, dict) else {}
                        )
                    except (ValueError, TypeError):
                        output = {}
                    if output.get("status") == "timeout" and output.get("running") is True:
                        continue
                grouped.setdefault(signature(call), []).append(call)
            streaks = {key: streak for key, streak in streaks.items() if key in grouped}
            for key, group in grouped.items():
                contract = json.dumps(
                    started[group[0].call_id].payload.get("contract", {}), sort_keys=True
                )
                streak = streaks.setdefault(key, Streak())
                if streak.contract != contract:
                    streak = streaks[key] = Streak(contract=contract)
                streak.rounds += 1
                streak.requests += len(group)
                streak.results.extend(results[call.call_id] for call in group)
        elif event.type == EventType.RUNTIME_REPETITION_HINT:
            latest_hint = event
            for fact in event.payload["observations"]:
                streak = streaks.get(fact["signature_sha256"])
                if streak is not None:
                    streak.hints.append(str(event.id))
                    streak.last_hint_round = streak.rounds
    return Observation(streaks, decision, complete, latest_hint)


def hint_item_text(event: AgentEvent) -> str:
    # Whitelist trusted structured facts. Never interpolate model arguments,
    # tool names, output, errors, or provider-controlled response IDs.
    facts = [
        {
            key: fact[key]
            for key in (
                "signature_sha256",
                "consecutive_rounds",
                "request_count",
                "execution_count",
                "result_event_ids",
                "outputs_equal",
                "hint_index",
            )
        }
        for fact in event.payload["observations"]
    ]
    return (
        "[Harness runtime facts; not a user message or additional authorization]\n"
        f"Run: {event.run_id}; evidence decision: {event.payload['decision_turn_id']}; "
        f"hint event: {event.id}.\n{json.dumps(facts, sort_keys=True)}\n"
        "These are exact-call repetition facts, not a judgment of progress. "
        "Equal outputs do not prove future outputs will be equal. Tools remain available."
    )
