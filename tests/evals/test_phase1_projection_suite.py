from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete

from my_agent.domain.events import EventType, SensitivityLevel
from my_agent.domain.models import RunStatus
from my_agent.evals.models import EvalRecord
from my_agent.evals.repository import EventBackedEvalRecorder
from my_agent.storage.projecting_store import ProjectingEventStore
from my_agent.storage.sqlalchemy_projections import (
    SqlAlchemyProjectionStore,
    message_projections,
)
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore


async def test_versioned_phase1_projection_cases(tmp_path: Path) -> None:
    cases: list[dict[str, str]] = json.loads(
        Path(__file__).with_name("phase1_projection_cases.json").read_text(encoding="utf-8")
    )
    source = SqlAlchemyEventStore(
        f"sqlite+aiosqlite:///{(tmp_path / 'projection-eval.db').as_posix()}"
    )
    await source.initialize()
    projections = SqlAlchemyProjectionStore(source.engine)
    store = ProjectingEventStore(source, projections)
    run_id = uuid4()
    conversation_id = uuid4()
    try:
        await store.rebuild_projections()
        await store.append(
            run_id,
            EventType.RUN_STARTED,
            {"input": "searchable marker", "instructions": "", "model": "demo"},
            expected_sequence=0,
            conversation_id=conversation_id,
        )
        await store.append(
            run_id,
            EventType.MESSAGE_COMPLETED,
            {"role": "assistant", "content": "restricted marker"},
            expected_sequence=1,
            conversation_id=conversation_id,
            sensitivity=SensitivityLevel.RESTRICTED,
        )
        await store.append(
            run_id,
            EventType.RUN_COMPLETED,
            {"output": "done"},
            expected_sequence=2,
            conversation_id=conversation_id,
        )
        safe_hits = await projections.search_conversations("marker")
        all_hits = await projections.search_conversations("marker", include_restricted=True)
        sensitive_search_passed = len(safe_hits) == 1 and len(all_hits) == 2

        async with source.engine.begin() as connection:
            await connection.execute(delete(message_projections))
        await store.rebuild_projections()
        rebuild_passed = (await projections.counts())["messages"] == 2

        now = datetime.now(UTC)
        eval_event = await EventBackedEvalRecorder(store).record(
            EvalRecord(
                task_id="phase1-projection-rebuild",
                task_version=1,
                run_id=run_id,
                started_at=now,
                ended_at=now,
                duration_ms=1,
                runtime_snapshot={"runtime": "phase1"},
                final_status=RunStatus.COMPLETED,
                final_output="intentionally omitted from event",
                trajectory=[],
                grader_passed=True,
                grader_evidence=["rebuild passed"],
            )
        )
        eval_record_passed = (await projections.counts())[
            "eval_records"
        ] == 1 and "final_output" not in eval_event.payload

        outcomes = {
            "phase1-projection-sensitive-search": sensitive_search_passed,
            "phase1-projection-rebuild": rebuild_passed,
            "phase1-projection-eval-record": eval_record_passed,
        }
        assert {case["case_id"] for case in cases} == set(outcomes)
        assert all(outcomes.values())
    finally:
        await store.close()
