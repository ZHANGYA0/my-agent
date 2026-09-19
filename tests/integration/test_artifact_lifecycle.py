from __future__ import annotations

import hashlib
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from my_agent.application.service import AgentService
from my_agent.artifacts.local import ArtifactIntegrityError, LocalArtifactStore
from my_agent.artifacts.service import ArtifactAccessError, ArtifactService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.invariants import validate_run_events
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.projecting_store import ProjectingEventStore
from my_agent.storage.sqlalchemy_projections import SqlAlchemyProjectionStore
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.builtin.files import WriteTextFileTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


class _FileProvider:
    name = "scripted"

    def __init__(self) -> None:
        self._calls = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        self._calls += 1
        if self._calls == 1:
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="write-report",
                        name="write_text_file",
                        arguments={
                            "path": "report.txt",
                            "content": "alpha artifact\n",
                            "source_paths": ["input.txt"],
                        },
                    )
                ]
            )
        return ModelResponse(final_text="report created")


async def _runtime(
    tmp_path: Path,
) -> tuple[
    AgentService,
    ProjectingEventStore,
    SqlAlchemyProjectionStore,
    LocalToolResultStore,
]:
    (tmp_path / "input.txt").write_text("source material", encoding="utf-8")
    source = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{(tmp_path / 'artifacts.db').as_posix()}")
    await source.initialize()
    projections = SqlAlchemyProjectionStore(source.engine)
    events = ProjectingEventStore(source, projections)
    await events.rebuild_projections()
    blobs = LocalToolResultStore(tmp_path / "blob-store")
    registry = ToolRegistry([WriteTextFileTool()])
    runtime = AgentLoop(
        provider=_FileProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(
            registry,
            result_store=blobs,
            artifact_store=blobs,
        ),
        policy=DefaultPolicyEngine(auto_approve_workspace_writes=True),
        event_store=events,
        options=RunOptions(workspace=tmp_path, max_turns=3),
    )
    return AgentService(runtime, events), events, projections, blobs


async def test_workspace_file_becomes_event_backed_previewable_artifact(tmp_path: Path) -> None:
    service, events, projections, blobs = await _runtime(tmp_path)
    try:
        view = await service.start("create report", model="scripted", instructions="safe")
        validate_run_events(view.events)
        created = [event for event in view.events if event.type == EventType.ARTIFACT_CREATED]

        assert len(created) == 1
        artifact_event = created[0]
        assert artifact_event.artifact_id == f"sha256:{artifact_event.payload['sha256']}"
        assert artifact_event.payload["filename"] == "report.txt"
        source_digest = hashlib.sha256(b"source material").hexdigest()
        assert artifact_event.payload["derived_from"] == [
            {
                "path": "input.txt",
                "artifact_id": f"sha256:{source_digest}",
                "sha256": source_digest,
            }
        ]
        invalid_artifact = artifact_event.model_copy(
            update={
                "payload": {
                    **artifact_event.payload,
                    "derived_from": [
                        {
                            "path": "../outside.txt",
                            "artifact_id": f"sha256:{source_digest}",
                            "sha256": source_digest,
                        }
                    ],
                }
            }
        )
        invalid_events = [
            invalid_artifact if event.id == artifact_event.id else event for event in view.events
        ]
        with pytest.raises(ValueError, match="valid active tool content reference"):
            validate_run_events(invalid_events)
        assert [event.type for event in view.events].index(EventType.ARTIFACT_CREATED) < [
            event.type for event in view.events
        ].index(EventType.TOOL_COMPLETED)
        completed = next(event for event in view.events if event.type == EventType.TOOL_COMPLETED)
        assert completed.payload["artifact_ids"] == [artifact_event.artifact_id]

        artifact_id = str(artifact_event.artifact_id)
        artifacts = ArtifactService(events, blobs)
        preview = await artifacts.preview(
            artifact_id,
            conversation_id=view.state.conversation_id,
            limit_bytes=8,
        )
        metadata, exported = await artifacts.export(
            artifact_id,
            conversation_id=view.state.conversation_id,
        )
        assert preview.content == "alpha ar"
        assert preview.metadata.derived_from[0].path == "input.txt"
        assert preview.truncated is True
        assert metadata.filename == "report.txt"
        assert exported == (tmp_path / "report.txt").read_bytes()
        counts = await projections.counts()
        assert counts["artifacts"] == 1
        assert counts["artifact_references"] == 1
        listed = await projections.list_artifacts(view.state.conversation_id)
        assert [item.artifact_id for item in listed] == [artifact_id]
        assert listed[0].event_id == artifact_event.id
        projected = await projections.list_artifacts(view.state.conversation_id)
        assert [item.artifact_id for item in projected] == [artifact_id]

        with pytest.raises(ArtifactAccessError, match="not referenced"):
            await artifacts.read_bytes(artifact_id, conversation_id=uuid4())
    finally:
        await events.close()


async def test_content_address_deduplicates_and_detects_tampering(tmp_path: Path) -> None:
    blobs = LocalArtifactStore(tmp_path / "blobs")
    first = await blobs.save_text(uuid4(), "first", "same content")
    second = await blobs.save_text(uuid4(), "second", "same content")

    assert first.artifact_id == second.artifact_id
    assert first.deduplicated is False
    assert second.deduplicated is True
    assert await blobs.verify(first.artifact_id) is True

    blobs.blob_path_for_testing(first.artifact_id).write_bytes(b"tampered")
    assert await blobs.verify(first.artifact_id) is False
    with pytest.raises(ArtifactIntegrityError, match="verification"):
        await blobs.read_bytes(first.artifact_id)


async def test_legacy_run_scoped_tool_result_remains_readable(tmp_path: Path) -> None:
    run_id = uuid4()
    name = hashlib.sha256(b"legacy-call").hexdigest()
    legacy_root = tmp_path / "legacy"
    legacy_path = legacy_root / str(run_id) / f"{name}.txt"
    legacy_path.parent.mkdir(parents=True)
    legacy_path.write_text("legacy content", encoding="utf-8")
    blobs = LocalToolResultStore(tmp_path / "new", legacy_root=legacy_root)

    chunk = await blobs.read_text(
        f"tool-result://{run_id}/{name}",
        run_id=run_id,
        offset_bytes=0,
        limit_bytes=1024,
    )

    assert chunk.content == "legacy content"


async def test_artifact_reference_is_conversation_scoped_after_rebuild(tmp_path: Path) -> None:
    service, events, projections, blobs = await _runtime(tmp_path)
    try:
        view = await service.start("create report", model="scripted", instructions="safe")
        artifact_event = next(
            event for event in view.events if event.type == EventType.ARTIFACT_CREATED
        )
        before = await projections.counts()
        await events.rebuild_projections()
        after = await projections.counts()

        assert before == after
        metadata = await ArtifactService(events, blobs).metadata(
            str(artifact_event.artifact_id),
            conversation_id=UUID(str(view.state.conversation_id)),
        )
        assert metadata.event_id == artifact_event.id
    finally:
        await events.close()


@pytest.mark.skipif(
    "MY_AGENT_TEST_POSTGRES_URL" not in os.environ,
    reason="MY_AGENT_TEST_POSTGRES_URL is not configured",
)
async def test_postgres_artifact_projection_matches_sqlite(tmp_path: Path) -> None:
    source = SqlAlchemyEventStore(os.environ["MY_AGENT_TEST_POSTGRES_URL"])
    await source.initialize()
    projections = SqlAlchemyProjectionStore(source.engine)
    events = ProjectingEventStore(source, projections)
    blobs = LocalArtifactStore(tmp_path / "postgres-artifacts")
    run_id = uuid4()
    stored = await blobs.save_text(run_id, "postgres", "postgres artifact")
    try:
        await events.rebuild_projections()
        await events.append(
            run_id,
            EventType.RUN_STARTED,
            {"input": "artifact", "model": "test", "instructions": ""},
            expected_sequence=0,
        )
        created = await events.append(
            run_id,
            EventType.ARTIFACT_CREATED,
            {
                "sha256": stored.sha256,
                "total_bytes": stored.total_bytes,
                "media_type": stored.media_type,
                "filename": stored.filename,
                "source_kind": "uploaded",
                "source_call_id": None,
            },
            expected_sequence=1,
            artifact_id=stored.artifact_id,
        )
        listed = await projections.list_artifacts(run_id)
        assert any(item.event_id == created.id for item in listed)
    finally:
        await events.close()
