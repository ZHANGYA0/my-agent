"""不依赖存储框架的 Artifact 数据契约。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from my_agent.domain.events import SensitivityLevel


class ArtifactLineage(BaseModel):
    """一个生成产物所依据的 workspace 输入内容地址。"""

    path: str = Field(min_length=1)
    artifact_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class StoredArtifact(BaseModel):
    artifact_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    total_bytes: int = Field(ge=0)
    media_type: str
    filename: str
    source_kind: Literal["tool_result", "workspace_file", "uploaded"]
    deduplicated: bool = False
    derived_from: list[ArtifactLineage] = Field(default_factory=lambda: list[ArtifactLineage]())


class ArtifactMetadata(BaseModel):
    artifact_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    total_bytes: int = Field(ge=0)
    media_type: str
    filename: str
    source_kind: str
    source_call_id: str | None = None
    derived_from: list[ArtifactLineage] = Field(default_factory=lambda: list[ArtifactLineage]())
    event_id: UUID
    run_id: UUID
    conversation_id: UUID
    sensitivity: SensitivityLevel
    created_at: datetime


class ArtifactPreview(BaseModel):
    metadata: ArtifactMetadata
    content: str | None = None
    returned_bytes: int = Field(ge=0)
    truncated: bool
    binary: bool
    preview_kind: Literal["text", "pdf_text", "binary"]
