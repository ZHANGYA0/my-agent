"""Artifact blob 端口; 元数据事实保存在 AgentEvent。"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol
from uuid import UUID

from my_agent.artifacts.models import StoredArtifact


class ArtifactBlobStore(Protocol):
    async def save_upload(
        self,
        content: bytes,
        *,
        filename: str,
        media_type: str,
    ) -> StoredArtifact: ...

    async def save_text(
        self,
        run_id: UUID,
        call_id: str,
        content: str,
        *,
        media_type: str = "text/plain",
        filename: str | None = None,
    ) -> StoredArtifact: ...

    async def save_file(
        self,
        run_id: UUID,
        call_id: str,
        path: Path,
        *,
        workspace: Path,
    ) -> StoredArtifact: ...

    async def read_bytes(self, artifact_id: str) -> bytes: ...

    async def verify(self, artifact_id: str) -> bool: ...
