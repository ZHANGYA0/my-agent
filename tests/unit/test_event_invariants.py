from __future__ import annotations

from uuid import uuid4

import pytest

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.runtime.invariants import (
    EventStreamInvariantError,
    validate_conversation_events,
    validate_run_events,
)
from my_agent.runtime.reducer import reduce_events


def test_legacy_event_without_new_envelope_fields_remains_readable() -> None:
    run_id = uuid4()
    event = AgentEvent.model_validate(
        {
            "id": str(uuid4()),
            "run_id": str(run_id),
            "sequence": 1,
            "type": "run.started",
            "payload": {"input": "old", "model": "old", "instructions": "safe"},
            "occurred_at": "2026-01-01T00:00:00Z",
            "schema_version": 1,
        }
    )

    assert event.resolved_conversation_id == run_id
    assert event.parent_event_id is None
    assert event.sensitivity == SensitivityLevel.SENSITIVE
    assert validate_run_events([event]) == [event]


def test_v3_run_rejects_a_broken_causal_link() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        conversation_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "new", "model": "test", "instructions": "safe"},
    )
    completed = AgentEvent(
        run_id=run_id,
        conversation_id=run_id,
        parent_event_id=uuid4(),
        sequence=2,
        type=EventType.RUN_COMPLETED,
        payload={"output": "done"},
    )

    with pytest.raises(EventStreamInvariantError, match="must reference sequence 1"):
        validate_run_events([started, completed])


def test_run_rejects_events_after_a_terminal_fact() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        conversation_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "new", "model": "test", "instructions": "safe"},
    )
    completed = AgentEvent(
        run_id=run_id,
        conversation_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.RUN_COMPLETED,
        payload={"output": "done"},
    )
    late = AgentEvent(
        run_id=run_id,
        conversation_id=run_id,
        parent_event_id=completed.id,
        sequence=3,
        type=EventType.TURN_STARTED,
        sensitivity=SensitivityLevel.INTERNAL,
        payload={"turn": 2},
    )

    with pytest.raises(EventStreamInvariantError, match="terminal event"):
        validate_run_events([started, completed, late])


def test_conversation_rejects_follow_up_link_to_non_latest_parent_event() -> None:
    conversation_id = uuid4()
    root_run_id = uuid4()
    child_run_id = uuid4()
    root_start = AgentEvent(
        run_id=root_run_id,
        conversation_id=conversation_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "root", "model": "test", "instructions": "safe"},
    )
    root_complete = AgentEvent(
        run_id=root_run_id,
        conversation_id=conversation_id,
        parent_event_id=root_start.id,
        sequence=2,
        type=EventType.RUN_COMPLETED,
        payload={"output": "done"},
    )
    child_start = AgentEvent(
        run_id=child_run_id,
        conversation_id=conversation_id,
        parent_run_id=root_run_id,
        parent_event_id=root_start.id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "child", "model": "test", "instructions": "safe"},
    )

    with pytest.raises(EventStreamInvariantError, match="latest event"):
        validate_conversation_events([root_start, root_complete, child_start])


def test_v4_model_result_must_match_active_call() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "model", "model": "test", "instructions": "safe"},
    )
    model_started = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        model_call_id=uuid4(),
        sequence=2,
        type=EventType.MODEL_STARTED,
    )
    model_completed = AgentEvent(
        run_id=run_id,
        parent_event_id=model_started.id,
        model_call_id=uuid4(),
        sequence=3,
        type=EventType.MODEL_COMPLETED,
    )

    with pytest.raises(EventStreamInvariantError, match="does not match"):
        validate_run_events([started, model_started, model_completed])


def test_v4_approval_decision_must_match_paused_approval() -> None:
    run_id = uuid4()
    approval_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "approval", "model": "test", "instructions": "safe"},
        schema_version=4,
    )
    required = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        approval_id=approval_id,
        sequence=2,
        type=EventType.TOOL_APPROVAL_REQUIRED,
        schema_version=4,
    )
    paused = AgentEvent(
        run_id=run_id,
        parent_event_id=required.id,
        approval_id=approval_id,
        sequence=3,
        type=EventType.RUN_PAUSED,
        schema_version=4,
    )
    approved = AgentEvent(
        run_id=run_id,
        parent_event_id=paused.id,
        approval_id=uuid4(),
        sequence=4,
        type=EventType.TOOL_APPROVED,
        schema_version=4,
    )

    with pytest.raises(EventStreamInvariantError, match="id does not match"):
        validate_run_events([started, required, paused, approved])


def test_legacy_pending_approval_gets_a_stable_projection_id() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "approval", "model": "test", "instructions": "safe"},
        schema_version=3,
    )
    required = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.TOOL_APPROVAL_REQUIRED,
        payload={"call": {"call_id": "old", "name": "echo", "arguments": {}}},
        schema_version=3,
    )
    paused = AgentEvent(
        run_id=run_id,
        parent_event_id=required.id,
        sequence=3,
        type=EventType.RUN_PAUSED,
        schema_version=3,
    )

    first = reduce_events([started, required, paused])
    second = reduce_events([started, required, paused])
    assert first.pending_approval_id is not None
    assert first.pending_approval_id == second.pending_approval_id


def test_completed_run_cannot_leave_steering_pending() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "start", "model": "test", "instructions": "safe"},
    )
    requested = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.STEERING_REQUESTED,
        payload={"input": "change"},
    )
    completed = AgentEvent(
        run_id=run_id,
        parent_event_id=requested.id,
        sequence=3,
        type=EventType.RUN_COMPLETED,
        payload={"output": "stale"},
    )

    with pytest.raises(EventStreamInvariantError, match="steering requests pending"):
        validate_run_events([started, requested, completed])


def test_steering_applied_must_reference_a_pending_request() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "start", "model": "test", "instructions": "safe"},
    )
    applied = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.STEERING_APPLIED,
        payload={"request_event_ids": [str(uuid4())]},
    )

    with pytest.raises(EventStreamInvariantError, match="pending steering"):
        validate_run_events([started, applied])


def test_retry_marker_must_match_started_source() -> None:
    run_id = uuid4()
    source_run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={
            "input": "same",
            "model": "test",
            "instructions": "safe",
            "operation": "retry",
            "retry_of_run_id": str(source_run_id),
        },
    )
    marker = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.RUN_RETRY_STARTED,
        payload={"source_run_id": str(uuid4())},
    )

    with pytest.raises(EventStreamInvariantError, match="must match"):
        validate_run_events([started, marker])


def test_undo_target_must_be_an_ancestor() -> None:
    conversation_id = uuid4()
    root_run_id = uuid4()
    unrelated_run_id = uuid4()
    undo_run_id = uuid4()
    root = AgentEvent(
        run_id=root_run_id,
        conversation_id=conversation_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "root", "model": "test", "instructions": "safe"},
    )
    unrelated = AgentEvent(
        run_id=unrelated_run_id,
        conversation_id=conversation_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "other", "model": "test", "instructions": "safe"},
        schema_version=2,
    )
    undo_start = AgentEvent(
        run_id=undo_run_id,
        conversation_id=conversation_id,
        parent_run_id=root_run_id,
        parent_event_id=root.id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={
            "input": "",
            "model": "test",
            "instructions": "safe",
            "operation": "undo",
            "undo_of_run_id": str(unrelated_run_id),
        },
    )
    applied = AgentEvent(
        run_id=undo_run_id,
        conversation_id=conversation_id,
        parent_event_id=undo_start.id,
        sequence=2,
        type=EventType.CONVERSATION_UNDO_APPLIED,
        payload={"target_run_id": str(unrelated_run_id)},
    )

    with pytest.raises(EventStreamInvariantError, match="earlier conversation run"):
        validate_conversation_events([root, unrelated, undo_start, applied])


def test_budget_exhausted_is_a_validated_terminal_fact() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "x", "model": "test", "instructions": "safe"},
    )
    exhausted = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.RUN_BUDGET_EXHAUSTED,
        payload={"dimension": "total_tokens", "limit": 10, "observed": 10},
    )
    late = AgentEvent(
        run_id=run_id,
        parent_event_id=exhausted.id,
        sequence=3,
        type=EventType.TURN_STARTED,
        payload={"turn": 1},
    )

    assert validate_run_events([started, exhausted]) == [started, exhausted]
    assert reduce_events([started, exhausted]).status.value == "failed"
    with pytest.raises(EventStreamInvariantError, match="terminal event"):
        validate_run_events([started, exhausted, late])


def test_budget_exhausted_rejects_unknown_dimension() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "x", "model": "test", "instructions": "safe"},
    )
    exhausted = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.RUN_BUDGET_EXHAUSTED,
        payload={"dimension": "money_guess", "limit": 1, "observed": 1},
    )

    with pytest.raises(EventStreamInvariantError, match="supported dimension"):
        validate_run_events([started, exhausted])


def test_budget_exhausted_accepts_fractional_cost_without_content() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "private", "model": "test", "instructions": "safe"},
    )
    exhausted = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.RUN_BUDGET_EXHAUSTED,
        payload={"dimension": "cost_usd", "limit": 0.01, "observed": 0.011},
    )

    assert validate_run_events([started, exhausted])[-1] == exhausted
    assert "private" not in repr(exhausted.payload)


def test_v12_compaction_rejects_nested_or_system_authority_summary() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "x", "model": "test", "instructions": "safe"},
    )
    compacted = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.CONTEXT_COMPACTED,
        payload={
            "source": {"contains_summary": False, "sha256": "a" * 64},
            "trust_level": "structure_validated_untrusted",
            "nesting_depth": 1,
            "replacement": {
                "kind": "message",
                "role": "system",
                "content": "untrusted",
                "context_origin": "compacted_summary",
                "context_trust": "structure_validated_untrusted",
            },
        },
    )

    with pytest.raises(EventStreamInvariantError, match="system authority"):
        validate_run_events([started, compacted])

    nested = compacted.model_copy(update={"payload": {**compacted.payload, "nesting_depth": 2}})
    with pytest.raises(EventStreamInvariantError, match="non-nested"):
        validate_run_events([started, nested])


def test_v13_conversation_compaction_rejects_control_event_as_summary_source() -> None:
    conversation_id = uuid4()
    root_run_id = uuid4()
    child_run_id = uuid4()
    root_started = AgentEvent(
        run_id=root_run_id,
        conversation_id=conversation_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "raw", "model": "test", "instructions": "safe"},
    )
    root_completed = AgentEvent(
        run_id=root_run_id,
        conversation_id=conversation_id,
        parent_event_id=root_started.id,
        sequence=2,
        type=EventType.RUN_COMPLETED,
        payload={"output": "done"},
    )
    child_started = AgentEvent(
        run_id=child_run_id,
        conversation_id=conversation_id,
        parent_run_id=root_run_id,
        parent_event_id=root_completed.id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "next", "model": "test", "instructions": "safe"},
    )
    compacted = AgentEvent(
        run_id=child_run_id,
        conversation_id=conversation_id,
        parent_event_id=child_started.id,
        sequence=2,
        type=EventType.CONVERSATION_CONTEXT_COMPACTED,
        payload={
            "scope": "conversation",
            "source": {
                "message_event_ids": [str(root_completed.id)],
                "message_count": 1,
                "contains_summary": False,
                "sha256": "a" * 64,
            },
            "trust_level": "structure_validated_untrusted",
            "nesting_depth": 1,
            "replacement": {
                "kind": "message",
                "role": "user",
                "content": "summary",
                "context_origin": "compacted_summary",
                "context_trust": "structure_validated_untrusted",
            },
        },
    )

    with pytest.raises(EventStreamInvariantError, match="summary or control"):
        validate_conversation_events([root_started, root_completed, child_started, compacted])


def test_v14_tool_progress_requires_an_active_execution() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "x", "model": "test", "instructions": "safe"},
    )
    progress = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.TOOL_PROGRESS,
        payload={
            "call_id": "missing",
            "progress": {"completed": 1, "total": 1, "unit": "item"},
        },
    )

    with pytest.raises(EventStreamInvariantError, match="active tool execution"):
        validate_run_events([started, progress])


def test_v14_tool_started_requires_complete_matching_contract_snapshot() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "x", "model": "test", "instructions": "safe"},
    )
    tool_started = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.TOOL_STARTED,
        payload={
            "call": {"call_id": "call-1", "name": "echo", "arguments": {}},
            "contract": {"name": "other", "version": "1"},
        },
    )

    with pytest.raises(EventStreamInvariantError, match="invalid contract snapshot"):
        validate_run_events([started, tool_started])


def test_v14_terminal_event_rejects_an_unclosed_tool_execution() -> None:
    run_id = uuid4()
    started = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.RUN_STARTED,
        payload={"input": "x", "model": "test", "instructions": "safe"},
    )
    contract = {
        "name": "echo",
        "version": "1",
        "risk_level": "r0_read_only",
        "side_effect_type": "none",
        "resource_scopes": [],
        "idempotency": "intrinsic",
        "timeout_seconds": 30,
        "max_concurrency": 1,
        "retry": {"max_attempts": 1, "backoff_seconds": 0},
        "max_result_bytes": 1000,
        "output_schema_sha256": "a" * 64,
    }
    tool_started = AgentEvent(
        run_id=run_id,
        parent_event_id=started.id,
        sequence=2,
        type=EventType.TOOL_STARTED,
        payload={
            "call": {"call_id": "call-1", "name": "echo", "arguments": {}},
            "contract": contract,
        },
    )
    completed = AgentEvent(
        run_id=run_id,
        parent_event_id=tool_started.id,
        sequence=3,
        type=EventType.RUN_COMPLETED,
        payload={"output": "done"},
    )

    with pytest.raises(EventStreamInvariantError, match="tool execution active"):
        validate_run_events([started, tool_started, completed])
