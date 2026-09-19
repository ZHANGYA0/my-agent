from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from my_agent.artifacts.local import LocalArtifactStore
from my_agent.domain.events import EventType
from my_agent.observability.opentelemetry import OpenTelemetryObservability
from my_agent.observability.semantics import ATTACHMENT_BYTES, OPERATION, PROJECT_SPAN
from my_agent.projects.reducer import reduce_project
from my_agent.projects.service import ProjectConflictError, ProjectService
from my_agent.storage.in_memory_event_store import InMemoryEventStore


async def test_project_and_attachment_are_rebuilt_from_agent_events(tmp_path: Path) -> None:
    events = InMemoryEventStore()
    blobs = LocalArtifactStore(tmp_path / "blobs")
    service = ProjectService(events, blobs, tmp_path)

    project = await service.create("Quarterly analysis", instructions="Use exact totals.")
    attachment = await service.upload(
        project.project_id,
        filename="sales.csv",
        media_type="text/csv",
        content=b"region,units\nnorth,7\n",
    )
    conversation_id = uuid4()
    await service.link_conversation(project.project_id, conversation_id)

    facts = await events.load(project.project_id)
    rebuilt = reduce_project(facts, project_id=project.project_id)
    assert [event.type for event in facts] == [
        EventType.PROJECT_CREATED,
        EventType.ARTIFACT_CREATED,
        EventType.PROJECT_CONVERSATION_LINKED,
    ]
    assert rebuilt.active_attachments == [attachment]
    assert rebuilt.conversation_ids == [conversation_id]
    assert (service.workspace_path(project.project_id) / "attachments/sales.csv").read_bytes() == (
        b"region,units\nnorth,7\n"
    )
    with pytest.raises(PermissionError):
        (service.workspace_path(project.project_id) / "attachments/sales.csv").write_bytes(
            b"tampered"
        )
    metadata, content = await service.attachment_content(
        project.project_id, attachment.attachment_id
    )
    assert metadata.artifact_id.startswith("sha256:")
    assert content == b"region,units\nnorth,7\n"

    removed = await service.remove_attachment(project.project_id, attachment.attachment_id)
    assert removed.active_attachments == []
    assert not (service.workspace_path(project.project_id) / "attachments/sales.csv").exists()
    with pytest.raises(KeyError, match="was not found"):
        await service.attachment_content(project.project_id, attachment.attachment_id)


async def test_project_workspaces_are_isolated_and_filenames_are_unique_per_project(
    tmp_path: Path,
) -> None:
    service = ProjectService(
        InMemoryEventStore(),
        LocalArtifactStore(tmp_path / "blobs"),
        tmp_path,
    )
    first = await service.create("First")
    second = await service.create("Second")

    await service.upload(
        first.project_id,
        filename="input.txt",
        media_type="text/plain",
        content=b"first",
    )
    await service.upload(
        second.project_id,
        filename="input.txt",
        media_type="text/plain",
        content=b"second",
    )

    assert service.workspace_path(first.project_id) != service.workspace_path(second.project_id)
    assert (
        service.workspace_path(first.project_id) / "attachments/input.txt"
    ).read_bytes() == b"first"
    assert (
        service.workspace_path(second.project_id) / "attachments/input.txt"
    ).read_bytes() == b"second"
    with pytest.raises(ProjectConflictError, match="already uses"):
        await service.upload(
            first.project_id,
            filename="input.txt",
            media_type="text/plain",
            content=b"duplicate",
        )


async def test_project_rejects_unsafe_or_oversized_uploads(tmp_path: Path) -> None:
    service = ProjectService(
        InMemoryEventStore(),
        LocalArtifactStore(tmp_path / "blobs"),
        tmp_path,
        max_attachment_bytes=4,
    )
    project = await service.create("Safe")

    with pytest.raises(ValueError, match="safe basename"):
        await service.upload(
            project.project_id,
            filename="../secret.txt",
            media_type="text/plain",
            content=b"x",
        )
    with pytest.raises(ValueError, match="exceeds"):
        await service.upload(
            project.project_id,
            filename="large.txt",
            media_type="text/plain",
            content=b"12345",
        )


async def test_project_spans_keep_metadata_and_drop_attachment_names(tmp_path: Path) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    observability = OpenTelemetryObservability(provider.get_tracer("project-test"))
    service = ProjectService(
        InMemoryEventStore(),
        LocalArtifactStore(tmp_path / "blobs"),
        tmp_path,
        observability=observability,
    )

    project = await service.create("Observed")
    attachment = await service.upload(
        project.project_id,
        filename="private-customer-list.csv",
        media_type="text/csv",
        content=b"customer\nprivate\n",
    )
    await service.attachment_content(project.project_id, attachment.attachment_id)
    await service.remove_attachment(project.project_id, attachment.attachment_id)

    spans = [span for span in exporter.get_finished_spans() if span.name == PROJECT_SPAN]
    operations = {span.attributes[OPERATION] for span in spans if span.attributes}
    assert operations == {
        "create",
        "upload_attachment",
        "download_attachment",
        "remove_attachment",
    }
    upload = next(span for span in spans if span.attributes[OPERATION] == "upload_attachment")
    assert upload.attributes[ATTACHMENT_BYTES] == len(b"customer\nprivate\n")
    assert "private-customer-list.csv" not in str([span.attributes for span in spans])
