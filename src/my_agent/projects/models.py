"""由 Project AgentEvent 重建的框架无关查询模型。"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from my_agent.domain.events import SensitivityLevel


class ProjectAttachment(BaseModel):
    attachment_id: UUID
    artifact_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    filename: str = Field(min_length=1, max_length=255)
    relative_path: str = Field(min_length=1, max_length=500)
    media_type: str = Field(min_length=1, max_length=160)
    total_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sensitivity: SensitivityLevel
    created_at: datetime
    removed: bool = False


class ProjectProjection(BaseModel):
    """Project event stream 的可重建当前视图; 不是独立事实源。"""

    project_id: UUID
    name: str = Field(min_length=1, max_length=120)
    instructions: str = Field(default="", max_length=20_000)
    workspace_path: str
    attachments: list[ProjectAttachment] = Field(default_factory=list[ProjectAttachment])
    conversation_ids: list[UUID] = Field(default_factory=list[UUID])
    created_at: datetime
    updated_at: datetime
    last_sequence: int = Field(ge=1)

    @property
    def active_attachments(self) -> list[ProjectAttachment]:
        return [attachment for attachment in self.attachments if not attachment.removed]
