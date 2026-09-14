from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

import pytest

from my_agent.artifacts.local import LocalArtifactStore
from my_agent.artifacts.service import ArtifactAccessError, ArtifactService
from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel


async def test_restricted_artifact_requires_explicit_access(tmp_path: Path) -> None:
    conversation_id = uuid4()
    run_id = uuid4()
    blobs = LocalArtifactStore(tmp_path / "blobs")
    stored = await blobs.save_text(run_id, "restricted", "classified")
    event = AgentEvent(
        run_id=run_id,
        conversation_id=conversation_id,
        sequence=1,
        type=EventType.ARTIFACT_CREATED,
        artifact_id=stored.artifact_id,
        sensitivity=SensitivityLevel.RESTRICTED,
        payload={
            "sha256": stored.sha256,
            "total_bytes": stored.total_bytes,
            "media_type": stored.media_type,
            "filename": stored.filename,
            "source_kind": stored.source_kind,
            "source_call_id": "restricted",
        },
    )

    class _Events:
        async def load_conversation(self, requested: UUID) -> list[AgentEvent]:
            return [event] if requested == conversation_id else []

    service = ArtifactService(_Events(), blobs)  # type: ignore[arg-type]
    with pytest.raises(ArtifactAccessError, match="explicitly authorized"):
        await service.preview(stored.artifact_id, conversation_id=conversation_id)

    preview = await service.preview(
        stored.artifact_id,
        conversation_id=conversation_id,
        include_restricted=True,
    )
    assert preview.content == "classified"
