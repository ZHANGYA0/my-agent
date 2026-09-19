"""面向 API/Web 的外部来源可重建视图。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from my_agent.domain.events import SensitivityLevel
from my_agent.domain.models import SourceReferenceKind


class SourceStatus(StrEnum):
    DISCOVERED = "discovered"
    READ = "read"
    FAILED = "failed"


class SourceView(BaseModel):
    source_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    url: str
    kind: SourceReferenceKind
    status: SourceStatus
    tool: str
    call_id: str
    title: str | None = None
    snippet: str | None = None
    rank: int | None = None
    status_code: int | None = None
    failure_type: str | None = None
    first_observed_at: datetime
    last_observed_at: datetime
    sensitivity: SensitivityLevel
