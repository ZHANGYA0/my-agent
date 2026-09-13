"""独立于工具实现的权限决策端口."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel

from my_agent.domain.models import ToolCall, ToolSpec
from my_agent.tools.protocol import ToolExecutionContext


class PolicyOutcome(StrEnum):
    """权限引擎只能作出允许、暂停审批或拒绝三种确定性决定."""

    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


class PolicyDecision(BaseModel):
    """决定及其可展示、可审计的原因."""

    outcome: PolicyOutcome
    reason: str
    basis: str = "policy"
    authorization_event_id: UUID | None = None


class PolicyEngine(Protocol):
    """根据可信 ToolSpec 和执行上下文判断是否可以执行."""

    async def evaluate(
        self, spec: ToolSpec, call: ToolCall, context: ToolExecutionContext
    ) -> PolicyDecision: ...
