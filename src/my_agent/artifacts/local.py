"""本地不可变内容寻址 Artifact blob adapter。"""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import os
import re
import tempfile
from pathlib import Path
from typing import Literal
from uuid import UUID

from my_agent.artifacts.models import StoredArtifact

_ARTIFACT_ID = re.compile(r"^sha256:(?P<digest>[0-9a-f]{64})$")


class ArtifactIntegrityError(RuntimeError):
    """blob 内容与内容地址不一致。"""


class LocalArtifactStore:
    """以 SHA-256 路径去重, 读取时始终复核完整性。"""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    async def save_upload(
        self,
        content: bytes,
        *,
        filename: str,
        media_type: str,
    ) -> StoredArtifact:
        return await asyncio.to_thread(
            self._save_bytes,
            content,
            media_type=media_type or "application/octet-stream",
            filename=_safe_filename(filename),
            source_kind="uploaded",
        )

    async def save_text(
        self,
        run_id: UUID,
        call_id: str,
        content: str,
        *,
        media_type: str = "text/plain",
        filename: str | None = None,
    ) -> StoredArtifact:
        del run_id
        resolved_filename = _safe_filename(filename or f"tool-result-{call_id}.txt")
        return await asyncio.to_thread(
            self._save_bytes,
            content.encode("utf-8"),
            media_type=media_type,
            filename=resolved_filename,
            source_kind="tool_result",
        )

    async def save_file(
        self,
        run_id: UUID,
        call_id: str,
        path: Path,
        *,
        workspace: Path,
    ) -> StoredArtifact:
        return await asyncio.to_thread(
            self._save_file_sync,
            run_id,
            call_id,
            path,
            workspace,
        )

    def _save_file_sync(
        self,
        run_id: UUID,
        call_id: str,
        path: Path,
        workspace: Path,
    ) -> StoredArtifact:
        del run_id, call_id
        root = workspace.resolve()
        target = path.resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise PermissionError("Artifact source must be a file inside the workspace.")
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return self._save_bytes(
            target.read_bytes(),
            media_type=media_type,
            filename=target.name,
            source_kind="workspace_file",
        )

    async def read_bytes(self, artifact_id: str) -> bytes:
        return await asyncio.to_thread(self._read_bytes_sync, artifact_id)

    def _read_bytes_sync(self, artifact_id: str) -> bytes:
        digest = _digest(artifact_id)
        target = self._blob_path(digest)
        if not target.is_file():
            raise FileNotFoundError("Artifact blob was not found.")
        content = target.read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ArtifactIntegrityError("Artifact blob failed SHA-256 verification.")
        return content

    async def verify(self, artifact_id: str) -> bool:
        try:
            await self.read_bytes(artifact_id)
        except (FileNotFoundError, ArtifactIntegrityError):
            return False
        return True

    def blob_path_for_testing(self, artifact_id: str) -> Path:
        """仅供 adapter 完整性测试定位 blob, 不进入应用端口。"""

        return self._blob_path(_digest(artifact_id))

    def _save_bytes(
        self,
        content: bytes,
        *,
        media_type: str,
        filename: str,
        source_kind: Literal["tool_result", "workspace_file", "uploaded"],
    ) -> StoredArtifact:
        digest = hashlib.sha256(content).hexdigest()
        artifact_id = f"sha256:{digest}"
        target = self._blob_path(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        deduplicated = target.exists()
        if deduplicated:
            existing = target.read_bytes()
            if hashlib.sha256(existing).hexdigest() != digest:
                raise ArtifactIntegrityError("Existing artifact blob failed verification.")
        else:
            descriptor, temporary_name = tempfile.mkstemp(prefix="artifact-", dir=target.parent)
            temporary = Path(temporary_name)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
            finally:
                if temporary.exists():
                    temporary.unlink()
        return StoredArtifact(
            artifact_id=artifact_id,
            sha256=digest,
            total_bytes=len(content),
            media_type=media_type,
            filename=filename,
            source_kind=source_kind,
            deduplicated=deduplicated,
        )

    def _blob_path(self, digest: str) -> Path:
        target = (self._root / "blobs" / "sha256" / digest[:2] / digest).resolve()
        if not target.is_relative_to(self._root):
            raise PermissionError("Artifact path escapes configured storage root.")
        return target


def _digest(artifact_id: str) -> str:
    match = _ARTIFACT_ID.fullmatch(artifact_id)
    if match is None:
        raise ValueError("Artifact ID is not a SHA-256 content address.")
    return match.group("digest")


def _safe_filename(filename: str) -> str:
    normalized = Path(filename).name.strip()
    if not normalized or normalized in {".", ".."}:
        return "artifact.bin"
    return normalized[:255]
