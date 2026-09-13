"""大型工具结果的不可变本地保存端口与 adapter。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel

_REFERENCE = re.compile(r"^tool-result://(?P<run>[0-9a-fA-F-]{36})/(?P<name>[0-9a-f]{64})$")


class StoredToolResult(BaseModel):
    ref: str
    total_bytes: int
    sha256: str


class ToolResultChunk(BaseModel):
    ref: str
    offset_bytes: int
    returned_bytes: int
    total_bytes: int
    has_more: bool
    content: str


class ToolResultStore(Protocol):
    async def save_text(self, run_id: UUID, call_id: str, content: str) -> StoredToolResult: ...

    async def read_text(
        self, ref: str, *, run_id: UUID, offset_bytes: int, limit_bytes: int
    ) -> ToolResultChunk: ...


class LocalToolResultStore:
    """工作区内的不可变原文快照; 引用不能跨 Run 读取。"""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    async def save_text(self, run_id: UUID, call_id: str, content: str) -> StoredToolResult:
        raw = content.encode("utf-8")
        content_hash = hashlib.sha256(raw).hexdigest()
        name = hashlib.sha256(call_id.encode("utf-8")).hexdigest()
        run_root = (self._root / str(run_id)).resolve()
        if not run_root.is_relative_to(self._root):
            raise PermissionError("Tool result path escapes configured storage root.")
        run_root.mkdir(parents=True, exist_ok=True)
        target = run_root / f"{name}.txt"
        if target.exists():
            existing = target.read_bytes()
            if hashlib.sha256(existing).hexdigest() != content_hash:
                raise ValueError(
                    "Tool result reference is immutable and already has other content."
                )
        else:
            target.write_bytes(raw)
        return StoredToolResult(
            ref=f"tool-result://{run_id}/{name}",
            total_bytes=len(raw),
            sha256=content_hash,
        )

    async def read_text(
        self, ref: str, *, run_id: UUID, offset_bytes: int, limit_bytes: int
    ) -> ToolResultChunk:
        match = _REFERENCE.fullmatch(ref)
        if match is None or UUID(match.group("run")) != run_id:
            raise PermissionError("Tool result reference is invalid or belongs to another run.")
        target = (self._root / str(run_id) / f"{match.group('name')}.txt").resolve()
        if not target.is_relative_to(self._root) or not target.is_file():
            raise FileNotFoundError("Tool result was not found.")
        raw = target.read_bytes()
        chunk = raw[offset_bytes : offset_bytes + limit_bytes]
        return ToolResultChunk(
            ref=ref,
            offset_bytes=offset_bytes,
            returned_bytes=len(chunk),
            total_bytes=len(raw),
            has_more=offset_bytes + len(chunk) < len(raw),
            content=chunk.decode("utf-8", errors="replace"),
        )
