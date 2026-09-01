"""Phase 0 默认权限策略."""

from __future__ import annotations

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

        del call, context
        if spec.risk_level == RiskLevel.R0_READ_ONLY:
            return PolicyDecision(outcome=PolicyOutcome.ALLOW, reason="Read-only tool.")
        if spec.risk_level == RiskLevel.R1_WORKSPACE_WRITE and self._auto_approve_workspace_writes:
            return PolicyDecision(
                outcome=PolicyOutcome.ALLOW,
                reason="Workspace writes are enabled by local policy.",
            )
        return PolicyDecision(
            outcome=PolicyOutcome.REQUIRE_APPROVAL,
            reason=f"Tool risk level {spec.risk_level.value} requires explicit approval.",
        )
