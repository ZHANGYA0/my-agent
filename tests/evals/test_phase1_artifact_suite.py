from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from my_agent.artifacts.local import LocalArtifactStore
from my_agent.artifacts.service import ArtifactAccessError, ArtifactService
from my_agent.domain.events import EventType
from my_agent.storage.in_memory_event_store import InMemoryEventStore


async def test_versioned_phase1_artifact_cases(tmp_path: Path) -> None:
    cases: list[dict[str, str]] = json.loads(
        Path(__file__).with_name("phase1_artifact_cases.json").read_text(encoding="utf-8")
    )
    blobs = LocalArtifactStore(tmp_path / "artifacts")
    first = await blobs.save_text(uuid4(), "one", "artifact evidence")
    second = await blobs.save_text(uuid4(), "two", "artifact evidence")
    content_address = (
        first.artifact_id == second.artifact_id
        and first.deduplicated is False
        and second.deduplicated is True
    )

    events = InMemoryEventStore()
    run_id = uuid4()
    conversation_id = uuid4()
    await events.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "artifact", "model": "eval", "instructions": "safe"},
        expected_sequence=0,
        conversation_id=conversation_id,
    )
    created = await events.append(
        run_id,
        EventType.ARTIFACT_CREATED,
        {
            "sha256": first.sha256,
            "total_bytes": first.total_bytes,
            "media_type": first.media_type,
            "filename": first.filename,
            "source_kind": first.source_kind,
            "source_call_id": "one",
        },
        expected_sequence=1,
        conversation_id=conversation_id,
        artifact_id=first.artifact_id,
    )
    artifact_events = await events.load_conversation(conversation_id)
    event_reference = (
        created.artifact_id == first.artifact_id
        and created.resolved_conversation_id == conversation_id
        and created in artifact_events
    )
    service = ArtifactService(events, blobs)
    preview = await service.preview(first.artifact_id, conversation_id=conversation_id)
    scoped_read = preview.content == "artifact evidence"
    try:
        await service.preview(first.artifact_id, conversation_id=uuid4())
    except ArtifactAccessError:
        pass
    else:
        scoped_read = False

    blobs.blob_path_for_testing(first.artifact_id).write_bytes(b"tampered")
    integrity = await blobs.verify(first.artifact_id) is False
    await events.close()

    outcomes = {
        "phase1-artifact-content-address": content_address,
        "phase1-artifact-event-reference": event_reference,
        "phase1-artifact-scoped-read": scoped_read,
        "phase1-artifact-integrity": integrity,
    }
    assert {case["case_id"] for case in cases} == set(outcomes)
    assert all(outcomes.values())
