"""大型工具结果的不可变本地保存端口与 adapter。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from my_agent.artifacts.local import ArtifactIntegrityError, LocalArtifactStore
from my_agent.artifacts.models import StoredArtifact

_REFERENCE = re.compile(r"^tool-result://(?P<run>[0-9a-fA-F-]{36})/(?P<name>[0-9a-f]{64})$")


class StoredToolResult(StoredArtifact):
    ref: str


class ToolResultChunk(BaseModel):
    ref: str
    offset_bytes: int
    returned_bytes: int
    total_bytes: int
    has_more: bool
    content: str
    content_base64: str | None = None
    source_tool: str | None = Field(default=None, exclude=True)


class ToolResultStore(Protocol):
    async def save_text(
        self,
        run_id: UUID,
        call_id: str,
        content: str,
        *,
        media_type: str = "text/plain",
        filename: str | None = None,
    ) -> StoredToolResult: ...

    async def read_text(
        self, ref: str, *, run_id: UUID, offset_bytes: int, limit_bytes: int
    ) -> ToolResultChunk: ...


class FailedResultCaptureWriter:
    def __init__(self, error: str) -> None:
        self.error = error
        self.total_bytes = 0

    def write(self, chunk: bytes) -> None:
        self.total_bytes += len(chunk)

    def finish(self) -> None:
        return None

    def abort(self) -> None:
        return None


class ResultCaptureWriter:
    """One bounded stream, written directly into the final artifact store's staging area."""

    def __init__(
        self, store: LocalToolResultStore, run_id: UUID, name: str, max_bytes: int
    ) -> None:
        self._store = store
        self._run_id = run_id
        self._name = name
        self._max_bytes = max_bytes
        self.total_bytes = 0
        self.error: str | None = None
        self._digest = hashlib.sha256()
        staging = store.capture_staging_root()
        staging.mkdir(parents=True, exist_ok=True)
        descriptor, path = tempfile.mkstemp(prefix="capture-", dir=staging)
        self._path = Path(path)
        self._stream = os.fdopen(descriptor, "wb")

    def write(self, chunk: bytes) -> None:
        self.total_bytes += len(chunk)
        if self.error is not None:
            return
        if self.total_bytes > self._max_bytes:
            self.error = "capture_quota_exceeded"
            return
        try:
            self._stream.write(chunk)
            self._digest.update(chunk)
        except OSError as error:
            self.error = type(error).__name__

    def finish(self) -> StoredToolResult | None:
        try:
            if self.error is not None:
                return None
            self._stream.flush()
            os.fsync(self._stream.fileno())
            digest = self._digest.hexdigest()
            target = self._store.capture_blob_path(digest)
            target.parent.mkdir(parents=True, exist_ok=True)
            deduplicated = target.exists()
            self._stream.close()
            if deduplicated:
                existing = hashlib.sha256()
                with target.open("rb") as stream:
                    while chunk := stream.read(65_536):
                        existing.update(chunk)
                if existing.hexdigest() != digest:
                    raise ArtifactIntegrityError("Existing artifact blob failed verification.")
                self._path.unlink()
            else:
                os.replace(self._path, target)
            return StoredToolResult(
                artifact_id=f"sha256:{digest}",
                sha256=digest,
                total_bytes=self.total_bytes,
                media_type="text/plain",
                filename=self._name,
                source_kind="tool_result",
                deduplicated=deduplicated,
                ref=f"tool-result://{self._run_id}/{digest}",
            )
        except (OSError, ArtifactIntegrityError) as error:
            self.error = type(error).__name__
            return None
        finally:
            self._stream.close()
            if self._path.exists():
                self._path.unlink()

    def abort(self) -> None:
        self._stream.close()
        if self._path.exists():
            self._path.unlink()


class LocalToolResultStore(LocalArtifactStore):
    """内容寻址 Artifact adapter 的兼容 ToolResultStore 视图。"""

    def __init__(
        self,
        root: Path,
        *,
        legacy_root: Path | None = None,
        max_capture_bytes: int = 256 * 1024 * 1024,
    ) -> None:
        super().__init__(root)
        if max_capture_bytes < 1:
            raise ValueError("max_capture_bytes must be positive.")
        self._legacy_root = legacy_root.resolve() if legacy_root is not None else None
        self._max_capture_bytes = max_capture_bytes
        self._verified_blobs: dict[str, tuple[int, int]] = {}

    def open_capture(
        self, run_id: UUID, name: str
    ) -> ResultCaptureWriter | FailedResultCaptureWriter:
        try:
            return ResultCaptureWriter(self, run_id, name, self._max_capture_bytes)
        except OSError as error:
            return FailedResultCaptureWriter(type(error).__name__)

    def capture_staging_root(self) -> Path:
        return self._root / "blobs" / "staging"

    def capture_blob_path(self, digest: str) -> Path:
        return self._blob_path(digest)

    async def save_text(
        self,
        run_id: UUID,
        call_id: str,
        content: str,
        *,
        media_type: str = "text/plain",
        filename: str | None = None,
    ) -> StoredToolResult:
        if len(content.encode("utf-8")) > self._max_capture_bytes:
            raise ValueError("Tool result exceeds the configured capture quota.")
        artifact = await super().save_text(
            run_id,
            call_id,
            content,
            media_type=media_type,
            filename=filename,
        )
        return StoredToolResult(
            **artifact.model_dump(),
            ref=f"tool-result://{run_id}/{artifact.sha256}",
        )

    async def read_text(
        self, ref: str, *, run_id: UUID, offset_bytes: int, limit_bytes: int
    ) -> ToolResultChunk:
        match = _REFERENCE.fullmatch(ref)
        if match is None or UUID(match.group("run")) != run_id:
            raise PermissionError("Tool result reference is invalid or belongs to another run.")
        name = match.group("name")
        return await asyncio.to_thread(
            self._read_range_sync, ref, run_id, name, offset_bytes, limit_bytes
        )

    def _read_range_sync(
        self, ref: str, run_id: UUID, name: str, offset: int, limit: int
    ) -> ToolResultChunk:
        target = self.capture_blob_path(name)
        if target.is_file():
            stat = target.stat()
            signature = (stat.st_size, stat.st_mtime_ns)
            if self._verified_blobs.get(name) != signature:
                digest = hashlib.sha256()
                with target.open("rb") as stream:
                    while block := stream.read(65_536):
                        digest.update(block)
                if digest.hexdigest() != name:
                    raise ArtifactIntegrityError("Artifact blob failed SHA-256 verification.")
                self._verified_blobs[name] = signature
            with target.open("rb") as stream:
                stream.seek(offset)
                chunk = stream.read(limit)
            total = stat.st_size
        else:
            raw = self._read_legacy(run_id, name)
            chunk = raw[offset : offset + limit]
            total = len(raw)
        try:
            content = chunk.decode("utf-8")
            content_base64 = None
        except UnicodeDecodeError:
            content = chunk.decode("utf-8", errors="replace")
            content_base64 = base64.b64encode(chunk).decode("ascii")
        return ToolResultChunk(
            ref=ref,
            offset_bytes=offset,
            returned_bytes=len(chunk),
            total_bytes=total,
            has_more=offset + len(chunk) < total,
            content=content,
            content_base64=content_base64,
        )

    def _read_legacy(self, run_id: UUID, name: str) -> bytes:
        if self._legacy_root is None:
            raise FileNotFoundError("Tool result was not found.")
        target = (self._legacy_root / str(run_id) / f"{name}.txt").resolve()
        if not target.is_relative_to(self._legacy_root) or not target.is_file():
            raise FileNotFoundError("Tool result was not found.")
        return target.read_bytes()
