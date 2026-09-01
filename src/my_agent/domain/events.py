"""Runtime 的事件语言.

事件名描述已经发生的事实, 不描述命令. 例如 `tool.proposed` 只说明模型提出调用,
不能被误解为工具已经获准执行.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class EventType(StrEnum):
    """所有可持久化事件类型, 按 run、turn、model、tool 和 context 分组."""

    RUN_STARTED = "run.started"
    RUN_PAUSED = "run.paused"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    TURN_STARTED = "turn.started"
    TURN_COMPLETED = "turn.completed"
    MESSAGE_COMPLETED = "message.completed"
    MODEL_STARTED = "model.started"
    MODEL_COMPLETED = "model.completed"
    MODEL_FAILED = "model.failed"
    TOOL_PROPOSED = "tool.proposed"
    TOOL_APPROVAL_REQUIRED = "tool.approval_required"
    TOOL_APPROVED = "tool.approved"
    TOOL_DENIED = "tool.denied"
    TOOL_STARTED = "tool.started"
    TOOL_COMPLETED = "tool.completed"
    TOOL_FAILED = "tool.failed"
    CONTEXT_COMPACTED = "context.compacted"
    CONTEXT_COMPACTION_FAILED = "context.compaction_failed"


class AgentEvent(BaseModel):
    """Runtime 产生的一条不可变事实.

    sequence 由存储层分配. payload 必须保持 JSON 可序列化, 从而在不导入任何
    Provider SDK 的情况下重放 run.
    """

    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    sequence: int = Field(ge=1)
    type: EventType
    payload: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # Payload 结构发生不兼容变化时提升版本, 为旧事件迁移保留依据.
    schema_version: int = 1
