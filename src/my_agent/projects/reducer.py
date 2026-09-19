"""把项目控制流中的 AgentEvent 重放为 ProjectProjection。"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType
from my_agent.projects.models import ProjectAttachment, ProjectProjection


class ProjectEventInvariantError(ValueError):
    """项目事件流不完整、越界或语义冲突。"""


def reduce_project(events: Iterable[AgentEvent], *, project_id: UUID) -> ProjectProjection:
    ordered = sorted(events, key=lambda item: item.sequence)
    if not ordered:
        raise KeyError(f"Project {project_id} was not found.")
    if any(event.run_id != project_id for event in ordered):
        raise ProjectEventInvariantError("Project stream contains a different aggregate ID.")
    if [event.sequence for event in ordered] != list(range(1, len(ordered) + 1)):
        raise ProjectEventInvariantError("Project event sequence is not contiguous.")
    created = ordered[0]
    if created.type != EventType.PROJECT_CREATED:
        raise ProjectEventInvariantError("Project stream must start with project.created.")
    payload = created.payload
    projection = ProjectProjection(
        project_id=project_id,
        name=str(payload["name"]),
        instructions=str(payload.get("instructions", "")),
        workspace_path=str(payload["workspace_path"]),
        created_at=created.occurred_at,
        updated_at=created.occurred_at,
        last_sequence=created.sequence,
    )
    attachments: dict[UUID, ProjectAttachment] = {}
    conversation_ids: list[UUID] = []
    for event in ordered[1:]:
        if event.type == EventType.PROJECT_UPDATED:
            if "name" in event.payload:
                projection.name = str(event.payload["name"])
            if "instructions" in event.payload:
                projection.instructions = str(event.payload["instructions"])
        elif event.type == EventType.ARTIFACT_CREATED:
            if str(event.payload.get("project_id", "")) != str(project_id):
                raise ProjectEventInvariantError("Uploaded artifact belongs to another project.")
            attachment_id = UUID(str(event.payload["attachment_id"]))
            if attachment_id in attachments:
                raise ProjectEventInvariantError("Project attachment ID is not unique.")
            artifact_id = event.artifact_id
            if artifact_id is None:
                raise ProjectEventInvariantError("Uploaded artifact event has no artifact ID.")
            attachments[attachment_id] = ProjectAttachment(
                attachment_id=attachment_id,
                artifact_id=artifact_id,
                filename=str(event.payload["filename"]),
                relative_path=str(event.payload["relative_path"]),
                media_type=str(event.payload["media_type"]),
                total_bytes=int(event.payload["total_bytes"]),
                sha256=str(event.payload["sha256"]),
                sensitivity=event.sensitivity,
                created_at=event.occurred_at,
            )
        elif event.type == EventType.PROJECT_ATTACHMENT_REMOVED:
            attachment_id = UUID(str(event.payload["attachment_id"]))
            attachment = attachments.get(attachment_id)
            if attachment is None or attachment.removed:
                raise ProjectEventInvariantError(
                    "Removed attachment is missing or already removed."
                )
            attachment.removed = True
        elif event.type == EventType.PROJECT_CONVERSATION_LINKED:
            conversation_id = UUID(str(event.payload["conversation_id"]))
            if conversation_id not in conversation_ids:
                conversation_ids.append(conversation_id)
        else:
            raise ProjectEventInvariantError(
                f"Event {event.type.value} is not valid in a project stream."
            )
        projection.updated_at = event.occurred_at
        projection.last_sequence = event.sequence
    projection.attachments = list(attachments.values())
    projection.conversation_ids = conversation_ids
    return projection
