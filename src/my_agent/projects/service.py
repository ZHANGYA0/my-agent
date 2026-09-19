"""项目、附件和会话关联的事件溯源应用服务。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from pathlib import Path
from uuid import UUID, uuid4

from my_agent.artifacts.protocol import ArtifactBlobStore
from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.observability.protocol import NoopObservability, Observability
from my_agent.observability.semantics import (
    ATTACHMENT_BYTES,
    ATTACHMENT_ID,
    OPERATION,
    PROJECT_ID,
    PROJECT_SPAN,
)
from my_agent.projects.models import ProjectAttachment, ProjectProjection
from my_agent.projects.reducer import reduce_project
from my_agent.storage.protocol import EventStore

PROJECT_EVENT_TYPES = frozenset(
    {
        EventType.PROJECT_CREATED,
        EventType.PROJECT_UPDATED,
        EventType.PROJECT_CONVERSATION_LINKED,
        EventType.PROJECT_ATTACHMENT_REMOVED,
    }
)


class ProjectConflictError(ValueError):
    """项目操作与当前事实冲突。"""


class ProjectService:
    def __init__(
        self,
        event_store: EventStore,
        blobs: ArtifactBlobStore,
        workspace_root: Path,
        *,
        max_attachment_bytes: int = 25 * 1024 * 1024,
        observability: Observability | None = None,
    ) -> None:
        self._event_store = event_store
        self._blobs = blobs
        self._workspace_root = workspace_root.resolve()
        self._projects_root = self._workspace_root / ".my-agent" / "projects"
        self._max_attachment_bytes = max_attachment_bytes
        self._observability = observability or NoopObservability()

    async def create(
        self,
        name: str,
        *,
        instructions: str = "",
        project_id: UUID | None = None,
    ) -> ProjectProjection:
        resolved_name = _project_name(name)
        current_project_id = project_id or uuid4()
        if await self._event_store.load_latest(current_project_id) is not None:
            raise ProjectConflictError(f"Project {current_project_id} already exists.")
        workspace = self.workspace_path(current_project_id)
        workspace.mkdir(parents=True, exist_ok=True)
        relative = workspace.relative_to(self._workspace_root).as_posix()
        with self._observability.start_span(
            PROJECT_SPAN, {PROJECT_ID: str(current_project_id), OPERATION: "create"}
        ):
            await self._event_store.append(
                current_project_id,
                EventType.PROJECT_CREATED,
                {
                    "name": resolved_name,
                    "instructions": instructions,
                    "workspace_path": relative,
                },
                expected_sequence=0,
                conversation_id=current_project_id,
                sensitivity=SensitivityLevel.SENSITIVE,
            )
        return await self.get(current_project_id)

    async def get(self, project_id: UUID) -> ProjectProjection:
        projection = reduce_project(await self._event_store.load(project_id), project_id=project_id)
        await self._reconcile_workspace(projection)
        return projection

    async def list(self) -> list[ProjectProjection]:
        grouped: dict[UUID, list[AgentEvent]] = {}
        for event in await self._event_store.load_all():
            if event.type in PROJECT_EVENT_TYPES or (
                event.type == EventType.ARTIFACT_CREATED
                and event.payload.get("project_id") is not None
            ):
                grouped.setdefault(event.run_id, []).append(event)
        projects = [
            reduce_project(events, project_id=project_id) for project_id, events in grouped.items()
        ]
        projects.sort(key=lambda item: (item.updated_at, str(item.project_id)), reverse=True)
        return projects

    async def update(
        self,
        project_id: UUID,
        *,
        name: str | None = None,
        instructions: str | None = None,
    ) -> ProjectProjection:
        project = await self.get(project_id)
        changes: dict[str, str] = {}
        if name is not None:
            changes["name"] = _project_name(name)
        if instructions is not None:
            changes["instructions"] = instructions
        if not changes:
            return project
        with self._observability.start_span(
            PROJECT_SPAN, {PROJECT_ID: str(project_id), OPERATION: "update"}
        ):
            await self._event_store.append(
                project_id,
                EventType.PROJECT_UPDATED,
                changes,
                expected_sequence=project.last_sequence,
                conversation_id=project_id,
                sensitivity=SensitivityLevel.SENSITIVE,
            )
        return await self.get(project_id)

    async def upload(
        self,
        project_id: UUID,
        *,
        filename: str,
        media_type: str,
        content: bytes,
        sensitivity: SensitivityLevel = SensitivityLevel.SENSITIVE,
    ) -> ProjectAttachment:
        project = await self.get(project_id)
        safe_name = _attachment_filename(filename)
        if len(content) > self._max_attachment_bytes:
            raise ValueError(
                f"Attachment exceeds the {self._max_attachment_bytes}-byte project limit."
            )
        if any(
            item.filename.casefold() == safe_name.casefold() for item in project.active_attachments
        ):
            raise ProjectConflictError("An active attachment already uses this filename.")
        attachment_id = uuid4()
        relative_path = f"attachments/{safe_name}"
        with self._observability.start_span(
            PROJECT_SPAN,
            {
                PROJECT_ID: str(project_id),
                ATTACHMENT_ID: str(attachment_id),
                ATTACHMENT_BYTES: len(content),
                OPERATION: "upload_attachment",
            },
        ):
            stored = await self._blobs.save_upload(
                content,
                filename=safe_name,
                media_type=media_type or "application/octet-stream",
            )
            await self._event_store.append(
                project_id,
                EventType.ARTIFACT_CREATED,
                {
                    "project_id": str(project_id),
                    "attachment_id": str(attachment_id),
                    "sha256": stored.sha256,
                    "total_bytes": stored.total_bytes,
                    "media_type": stored.media_type,
                    "filename": stored.filename,
                    "relative_path": relative_path,
                    "source_kind": "uploaded",
                    "source_call_id": None,
                },
                expected_sequence=project.last_sequence,
                conversation_id=project_id,
                artifact_id=stored.artifact_id,
                sensitivity=sensitivity,
            )
            await asyncio.to_thread(
                _atomic_write,
                self.workspace_path(project_id) / relative_path,
                content,
            )
        refreshed = await self.get(project_id)
        return next(item for item in refreshed.attachments if item.attachment_id == attachment_id)

    async def remove_attachment(self, project_id: UUID, attachment_id: UUID) -> ProjectProjection:
        project = await self.get(project_id)
        attachment = next(
            (item for item in project.active_attachments if item.attachment_id == attachment_id),
            None,
        )
        if attachment is None:
            raise KeyError(f"Attachment {attachment_id} was not found in project {project_id}.")
        with self._observability.start_span(
            PROJECT_SPAN,
            {
                PROJECT_ID: str(project_id),
                ATTACHMENT_ID: str(attachment_id),
                OPERATION: "remove_attachment",
            },
        ):
            await self._event_store.append(
                project_id,
                EventType.PROJECT_ATTACHMENT_REMOVED,
                {
                    "attachment_id": str(attachment_id),
                    "artifact_id": attachment.artifact_id,
                    "relative_path": attachment.relative_path,
                },
                expected_sequence=project.last_sequence,
                conversation_id=project_id,
                sensitivity=SensitivityLevel.SENSITIVE,
            )
            _remove_materialized(self.workspace_path(project_id) / attachment.relative_path)
        return await self.get(project_id)

    async def link_conversation(self, project_id: UUID, conversation_id: UUID) -> ProjectProjection:
        project = await self.get(project_id)
        if conversation_id in project.conversation_ids:
            return project
        for candidate in await self.list():
            if candidate.project_id != project_id and conversation_id in candidate.conversation_ids:
                raise ProjectConflictError("Conversation already belongs to another project.")
        with self._observability.start_span(
            PROJECT_SPAN, {PROJECT_ID: str(project_id), OPERATION: "link_conversation"}
        ):
            await self._event_store.append(
                project_id,
                EventType.PROJECT_CONVERSATION_LINKED,
                {"conversation_id": str(conversation_id)},
                expected_sequence=project.last_sequence,
                conversation_id=project_id,
                sensitivity=SensitivityLevel.INTERNAL,
            )
        return await self.get(project_id)

    async def project_for_conversation(self, conversation_id: UUID) -> ProjectProjection | None:
        matches = [
            project for project in await self.list() if conversation_id in project.conversation_ids
        ]
        if len(matches) > 1:
            raise ProjectConflictError("Conversation is linked to more than one project.")
        return matches[0] if matches else None

    async def attachment_content(
        self, project_id: UUID, attachment_id: UUID
    ) -> tuple[ProjectAttachment, bytes]:
        project = await self.get(project_id)
        attachment = next(
            (item for item in project.active_attachments if item.attachment_id == attachment_id),
            None,
        )
        if attachment is None:
            raise KeyError(f"Attachment {attachment_id} was not found in project {project_id}.")
        with self._observability.start_span(
            PROJECT_SPAN,
            {
                PROJECT_ID: str(project_id),
                ATTACHMENT_ID: str(attachment_id),
                OPERATION: "download_attachment",
            },
        ):
            content = await self._blobs.read_bytes(attachment.artifact_id)
            if len(content) != attachment.total_bytes:
                raise ValueError("Attachment size does not match its creation event.")
        return attachment, content

    def workspace_path(self, project_id: UUID) -> Path:
        target = (self._projects_root / str(project_id) / "workspace").resolve()
        if not target.is_relative_to(self._workspace_root):
            raise PermissionError("Project workspace escapes the configured root.")
        return target

    async def runtime_instructions(
        self, project_id: UUID, base_instructions: str
    ) -> tuple[ProjectProjection, str]:
        project = await self.get(project_id)
        manifest = "\n".join(
            (
                f"- {attachment.relative_path} "
                f"({attachment.media_type}, {attachment.total_bytes} bytes)"
            )
            for attachment in project.active_attachments
        )
        sections = [base_instructions.strip()]
        if project.instructions.strip():
            sections.append(f"Project instructions:\n{project.instructions.strip()}")
        if manifest:
            sections.append(
                f"Project attachments are available as user-provided inputs at:\n{manifest}"
            )
        return project, "\n\n".join(section for section in sections if section)

    async def _reconcile_workspace(self, project: ProjectProjection) -> None:
        workspace = self.workspace_path(project.project_id)
        attachments_root = workspace / "attachments"
        attachments_root.mkdir(parents=True, exist_ok=True)
        active_paths = {item.relative_path for item in project.active_attachments}
        for attachment in project.active_attachments:
            target = workspace / attachment.relative_path
            current_digest = (
                await asyncio.to_thread(_file_digest, target) if target.is_file() else None
            )
            if current_digest != attachment.sha256:
                content = await self._blobs.read_bytes(attachment.artifact_id)
                await asyncio.to_thread(_atomic_write, target, content)
        for target in attachments_root.iterdir():
            relative = target.relative_to(workspace).as_posix()
            if target.is_file() and relative not in active_paths:
                _remove_materialized(target)


def _project_name(value: str) -> str:
    resolved = value.strip()
    if not resolved or len(resolved) > 120:
        raise ValueError("Project name must contain 1 to 120 characters.")
    return resolved


def _attachment_filename(value: str) -> str:
    resolved = Path(value).name.strip()
    if not resolved or resolved in {".", ".."} or resolved != value.strip():
        raise ValueError("Attachment filename must be a safe basename.")
    if any(ord(character) < 32 for character in resolved) or len(resolved) > 255:
        raise ValueError("Attachment filename contains unsupported characters.")
    return resolved


def _atomic_write(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.chmod(0o600)
    descriptor, temporary_name = tempfile.mkstemp(prefix="attachment-", dir=target.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        target.chmod(0o444)
    finally:
        temporary.unlink(missing_ok=True)


def _remove_materialized(target: Path) -> None:
    if target.exists():
        target.chmod(0o600)
        target.unlink()


def _file_digest(target: Path) -> str:
    return hashlib.sha256(target.read_bytes()).hexdigest()
