"""Phase 0 默认权限策略."""

from __future__ import annotations

from typing import cast

from my_agent.domain.models import RiskLevel, ToolCall, ToolSpec
from my_agent.policy.protocol import PolicyDecision, PolicyOutcome
from my_agent.tools.protocol import ToolExecutionContext


class DefaultPolicyEngine:
    """按 R0-R3 风险级别执行确定性权限规则.

    权限判断在代码中完成, 不依靠 System Prompt 中的软约束. 模型不能通过修改参数
    或返回文本自行提升权限.
    """

    def __init__(self, *, auto_approve_workspace_writes: bool = True) -> None:
        self._auto_approve_workspace_writes = auto_approve_workspace_writes

    async def evaluate(
        self, spec: ToolSpec, call: ToolCall, context: ToolExecutionContext
    ) -> PolicyDecision:
        """只读自动允许, 可选允许工作区写入, 其余要求人工批准."""

        if spec.risk_level == RiskLevel.R0_READ_ONLY and (
            any(scope.startswith("secret:") for scope in spec.resource_scopes)
            or _contains_secret_reference(call.arguments)
        ):
            return PolicyDecision(
                outcome=PolicyOutcome.DENY,
                reason="R0 tools cannot access secret references.",
                basis="secret_risk_floor",
            )
        if spec.risk_level == RiskLevel.R0_READ_ONLY:
            return PolicyDecision(
                outcome=PolicyOutcome.ALLOW,
                reason="Read-only tool.",
                basis="risk_r0",
            )
        permission = context.session_permission
        if permission is not None and permission.level.allows(spec.risk_level):
            return PolicyDecision(
                outcome=PolicyOutcome.ALLOW,
                reason=f"Session permission level: {permission.level.value}.",
                basis="session_permission",
                authorization_event_id=permission.event_id,
            )
        authorization = next(
            (
                grant
                for grant in context.session_authorizations
                if grant.tool_name == spec.name
                and grant.tool_version == spec.version
                and grant.risk_level == spec.risk_level
                and grant.resource_scopes == sorted(spec.resource_scopes)
            ),
            None,
        )
        if authorization is not None and spec.risk_level.supports_conversation_authorization:
            return PolicyDecision(
                outcome=PolicyOutcome.ALLOW,
                reason="Matching conversation authorization is active.",
                basis="conversation_authorization",
                authorization_event_id=authorization.grant_event_id,
            )
        if spec.risk_level == RiskLevel.R1_WORKSPACE_WRITE and self._auto_approve_workspace_writes:
            return PolicyDecision(
                outcome=PolicyOutcome.ALLOW,
                reason="Workspace writes are enabled by local policy.",
                basis="configured_policy",
            )
        return PolicyDecision(
            outcome=PolicyOutcome.REQUIRE_APPROVAL,
            reason=f"Tool risk level {spec.risk_level.value} requires explicit approval.",
        )


def _contains_secret_reference(value: object) -> bool:
    if isinstance(value, str):
        return value.startswith("secret://")
    if isinstance(value, dict):
        mapping = cast(dict[object, object], value)
        return any(_contains_secret_reference(item) for item in mapping.values())
    if isinstance(value, list):
        values = cast(list[object], value)
        return any(_contains_secret_reference(item) for item in values)
    return False
