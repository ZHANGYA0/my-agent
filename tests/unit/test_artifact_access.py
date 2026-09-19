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
    assert preview.preview_kind == "text"


async def test_pdf_preview_extracts_text_without_executing_binary_content(tmp_path: Path) -> None:
    conversation_id = uuid4()
    run_id = uuid4()
    blobs = LocalArtifactStore(tmp_path / "blobs")
    stored = await blobs.save_upload(
        _minimal_pdf("Previewed PDF text"),
        filename="brief.pdf",
        media_type="application/pdf",
    )
    event = AgentEvent(
        run_id=run_id,
        conversation_id=conversation_id,
        sequence=1,
        type=EventType.ARTIFACT_CREATED,
        artifact_id=stored.artifact_id,
        payload={
            "sha256": stored.sha256,
            "total_bytes": stored.total_bytes,
            "media_type": stored.media_type,
            "filename": stored.filename,
            "source_kind": "uploaded",
            "source_call_id": None,
        },
    )

    class _Events:
        async def load_conversation(self, requested: UUID) -> list[AgentEvent]:
            return [event] if requested == conversation_id else []

    preview = await ArtifactService(_Events(), blobs).preview(  # type: ignore[arg-type]
        stored.artifact_id,
        conversation_id=conversation_id,
    )

    assert preview.binary is False
    assert preview.preview_kind == "pdf_text"
    assert preview.content is not None and "Previewed PDF text" in preview.content


def _minimal_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    content = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(content))
        content.extend(f"{number} 0 obj\n".encode())
        content.extend(body)
        content.extend(b"\nendobj\n")
    xref = len(content)
    content.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    content.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        content.extend(f"{offset:010d} 00000 n \n".encode())
    content.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(content)
