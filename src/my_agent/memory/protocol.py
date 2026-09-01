"""长期记忆的领域端口.

Phase 0 只定义边界, 尚未提供默认实现, 因此系统不会悄悄保存推断出的用户偏好.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, Field


class MemoryRecord(BaseModel):
    """带来源元数据和命名空间的可管理记忆."""

    id: UUID
    namespace: str
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class MemoryStore(Protocol):
    """未来记忆 adapter 必须支持写入、查询和显式删除."""

    async def put(self, record: MemoryRecord) -> None: ...

    async def search(
        self, namespace: str, query: str, *, limit: int = 10
    ) -> list[MemoryRecord]: ...

    async def delete(self, record_id: UUID) -> None: ...
