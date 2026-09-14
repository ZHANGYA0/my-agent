"""大型工具结果的不可变本地保存端口与 adapter。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel

from my_agent.artifacts.local import LocalArtifactStore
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


class LocalToolResultStore(LocalArtifactStore):
    """内容寻址 Artifact adapter 的兼容 ToolResultStore 视图。"""

    def __init__(self, root: Path, *, legacy_root: Path | None = None) -> None:
        super().__init__(root)
        self._legacy_root = legacy_root.resolve() if legacy_root is not None else None

    async def save_text(
        self,
        run_id: UUID,
        call_id: str,
        content: str,
        *,
        media_type: str = "text/plain",
        filename: str | None = None,
    ) -> StoredToolResult:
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
        try:
            raw = await self.read_bytes(f"sha256:{name}")
        except FileNotFoundError:
            raw = self._read_legacy(run_id, name)
        chunk = raw[offset_bytes : offset_bytes + limit_bytes]
        return ToolResultChunk(
            ref=ref,
            offset_bytes=offset_bytes,
            returned_bytes=len(chunk),
            total_bytes=len(raw),
            has_more=offset_bytes + len(chunk) < len(raw),
            content=chunk.decode("utf-8", errors="replace"),
        )

    def _read_legacy(self, run_id: UUID, name: str) -> bytes:
        if self._legacy_root is None:
            raise FileNotFoundError("Tool result was not found.")
        target = (self._legacy_root / str(run_id) / f"{name}.txt").resolve()
        if not target.is_relative_to(self._legacy_root) or not target.is_file():
            raise FileNotFoundError("Tool result was not found.")
        return target.read_bytes()
