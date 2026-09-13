from __future__ import annotations

from uuid import uuid4

import pytest

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.runtime.invariants import (
    EventStreamInvariantError,
    validate_conversation_events,
    validate_run_events,
)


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
