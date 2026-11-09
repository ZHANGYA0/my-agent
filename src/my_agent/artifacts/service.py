"""Conversation-scoped Artifact 读取、预览和导出用例。"""

from __future__ import annotations

from io import BytesIO
from uuid import UUID

from my_agent.artifacts.models import ArtifactLineage, ArtifactMetadata, ArtifactPreview
from my_agent.artifacts.protocol import ArtifactBlobStore
from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.observability.protocol import NoopObservability, Observability
from my_agent.observability.semantics import (
    ARTIFACT_BYTES,
    ARTIFACT_ID,
    ARTIFACT_READ_SPAN,
    CONVERSATION_ID,
)
from my_agent.storage.protocol import EventStore


class ArtifactAccessError(PermissionError):
    """Artifact 不属于请求会话或敏感级别未被允许。"""


class ArtifactService:
    def __init__(
        self,
        event_store: EventStore,
        blobs: ArtifactBlobStore,
        observability: Observability | None = None,
    ) -> None:
        self._event_store = event_store
        self._blobs = blobs
        self._observability = observability or NoopObservability()

    async def metadata(
        self,
        artifact_id: str,
        *,
        conversation_id: UUID,
        include_restricted: bool = False,
    ) -> ArtifactMetadata:
        event = await self._authorized_event(
            artifact_id,
            conversation_id=conversation_id,
            include_restricted=include_restricted,
        )
        payload = event.payload
        sha256 = str(payload["sha256"])
        filename = str(payload["filename"])
        if artifact_id != f"sha256:{sha256}":
            raise ValueError("Artifact event hash does not match its content address.")
        if not filename or "/" in filename or "\\" in filename:
            raise ValueError("Artifact event filename is unsafe.")
        return ArtifactMetadata(
            artifact_id=artifact_id,
            sha256=sha256,
            total_bytes=int(payload["total_bytes"]),
            media_type=str(payload["media_type"]),
            filename=filename,
            source_kind=str(payload["source_kind"]),
            source_call_id=(
                str(payload["source_call_id"])
                if payload.get("source_call_id") is not None
                else None
            ),
            derived_from=[
                ArtifactLineage.model_validate(item)
                for item in payload.get("derived_from", [])
                if isinstance(item, dict)
            ],
            event_id=event.id,
            run_id=event.run_id,
            conversation_id=event.resolved_conversation_id,
            sensitivity=event.sensitivity,
            created_at=event.occurred_at,
        )

    async def read_bytes(
        self,
        artifact_id: str,
        *,
        conversation_id: UUID,
        include_restricted: bool = False,
    ) -> tuple[ArtifactMetadata, bytes]:
        with self._observability.start_span(
            ARTIFACT_READ_SPAN,
            {ARTIFACT_ID: artifact_id, CONVERSATION_ID: str(conversation_id)},
        ) as span:
            try:
                metadata = await self.metadata(
                    artifact_id,
                    conversation_id=conversation_id,
                    include_restricted=include_restricted,
                )
                content = await self._blobs.read_bytes(artifact_id)
                if len(content) != metadata.total_bytes:
                    raise ValueError("Artifact size does not match its creation event.")
            except Exception as error:
                span.set_error(type(error).__name__)
                raise
            span.set_attribute(ARTIFACT_BYTES, len(content))
            return metadata, content

    async def preview(
        self,
        artifact_id: str,
        *,
        conversation_id: UUID,
        include_restricted: bool = False,
        limit_bytes: int = 65_536,
    ) -> ArtifactPreview:
        if not 1 <= limit_bytes <= 65_536:
            raise ValueError("Artifact preview limit must be between 1 and 65536 bytes.")
        metadata, content = await self.read_bytes(
            artifact_id,
            conversation_id=conversation_id,
            include_restricted=include_restricted,
        )
        if metadata.media_type == "application/pdf":
            preview_content, truncated = _pdf_text_preview(content, limit_bytes=limit_bytes)
            return ArtifactPreview(
                metadata=metadata,
                content=preview_content,
                returned_bytes=len(preview_content.encode("utf-8")),
                truncated=truncated,
                binary=False,
                preview_kind="pdf_text",
            )
        binary = not _is_text(metadata.media_type)
        returned = min(len(content), limit_bytes)
        return ArtifactPreview(
            metadata=metadata,
            content=(
                content[:limit_bytes].decode("utf-8", errors="replace") if not binary else None
            ),
            returned_bytes=returned,
            truncated=len(content) > limit_bytes,
            binary=binary,
            preview_kind="binary" if binary else "text",
        )

    async def export(
        self,
        artifact_id: str,
        *,
        conversation_id: UUID,
        include_restricted: bool = False,
    ) -> tuple[ArtifactMetadata, bytes]:
        """返回经会话权限和完整性校验的原始字节, 供 CLI/HTTP adapter 导出。"""

        return await self.read_bytes(
            artifact_id,
            conversation_id=conversation_id,
            include_restricted=include_restricted,
        )

    async def _authorized_event(
        self,
        artifact_id: str,
        *,
        conversation_id: UUID,
        include_restricted: bool,
    ) -> AgentEvent:
        events = await self._event_store.load_conversation(conversation_id)
        candidates = [
            event
            for event in events
            if event.type == EventType.ARTIFACT_CREATED and event.artifact_id == artifact_id
        ]
        if not candidates:
            raise ArtifactAccessError("Artifact is not referenced by this conversation.")
        event = candidates[-1]
        if event.sensitivity == SensitivityLevel.RESTRICTED and not include_restricted:
            raise ArtifactAccessError("Restricted artifact access was not explicitly authorized.")
        return event


def _is_text(media_type: str) -> bool:
    return media_type.startswith("text/") or media_type in {
        "application/json",
        "application/xml",
        "application/javascript",
    }


def _pdf_text_preview(content: bytes, *, limit_bytes: int) -> tuple[str, bool]:
    if len(content) > 10 * 1024 * 1024:
        raise ValueError("PDF preview is limited to 10 MiB source files.")
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(content))
    if reader.is_encrypted:
        raise ValueError("Encrypted PDFs cannot be previewed.")
    extracted = "\n\n".join((page.extract_text() or "") for page in reader.pages[:100])
    encoded = extracted.encode("utf-8")
    returned = encoded[:limit_bytes].decode("utf-8", errors="ignore")
    return returned, len(reader.pages) > 100 or len(encoded) > limit_bytes
