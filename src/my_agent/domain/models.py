"""跨模块共享的领域对象.

这些模型刻意不引用 OpenAI、DeepSeek、FastAPI 或 SQLAlchemy 类型. Provider adapter
负责把厂商格式转换成这里的统一语义.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, cast
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from my_agent.domain.planning import PlanningPolicy, PlanSnapshot


class RiskLevel(StrEnum):
    """工具风险从只读到破坏性逐级升高."""

    R0_READ_ONLY = "r0_read_only"
    R1_WORKSPACE_WRITE = "r1_workspace_write"
    R2_EXTERNAL_OR_COMMAND = "r2_external_or_command"
    R3_DESTRUCTIVE = "r3_destructive"

    @property
    def supports_conversation_authorization(self) -> bool:
        return self in {RiskLevel.R1_WORKSPACE_WRITE, RiskLevel.R2_EXTERNAL_OR_COMMAND}


class ToolSideEffect(StrEnum):
    """工具与外部世界交互的类型, 不等价于是否改变状态。"""

    NONE = "none"
    RUN_STATE = "run_state"
    WORKSPACE_WRITE = "workspace_write"
    PROCESS = "process"
    NETWORK_READ = "network_read"
    NETWORK_WRITE = "network_write"
    BROWSER = "browser"
    MCP = "mcp"


class ToolIdempotency(StrEnum):
    """重复提交时的契约, Runtime 恢复只能依赖显式声明。"""

    NONE = "none"
    KEYED = "keyed"
    INTRINSIC = "intrinsic"


class SourceReferenceKind(StrEnum):
    """Agent 发现或实际读取外部来源的方式。"""

    SEARCH_RESULT = "search_result"
    PAGE_READ = "page_read"


class SourceReference(BaseModel):
    """工具输出中可提升为来源事实的最小、Provider 无关结构。"""

    kind: SourceReferenceKind
    url: str = Field(min_length=1, max_length=4_096)
    title: str | None = Field(default=None, max_length=500)
    snippet: str | None = Field(default=None, max_length=4_000)
    rank: int | None = Field(default=None, ge=1, le=100)
    status_code: int | None = Field(default=None, ge=100, le=599)

    @model_validator(mode="after")
    def validate_url(self) -> SourceReference:
        parsed = urlsplit(self.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Source URL must be an absolute HTTP(S) URL.")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Source URL cannot contain credentials.")
        return self

    @property
    def source_id(self) -> str:
        digest = hashlib.sha256(self.url.encode("utf-8")).hexdigest()
        return f"sha256:{digest}"


class ToolRetryPolicy(BaseModel):
    """工具 adapter 的有界重试声明。"""

    max_attempts: int = Field(default=1, ge=1, le=5)
    backoff_seconds: float = Field(default=0, ge=0, le=30)


# Historical events predate the trusted result_mode contract.
REFERENCE_TOOLS = frozenset({"tool_result_read", "tool_result_search"})


class ToolSpec(BaseModel):
    """给模型和权限引擎共同使用的工具公开说明."""

    name: str
    version: str = Field(default="1", min_length=1, max_length=100)
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] = Field(default_factory=dict[str, Any])
    risk_level: RiskLevel = RiskLevel.R0_READ_ONLY
    has_side_effects: bool = False
    supports_idempotency: bool = False
    side_effect_type: ToolSideEffect = ToolSideEffect.NONE
    resource_scopes: list[str] = Field(default_factory=list[str])
    # Trusted tool metadata, not a model argument: actual retrieval URL fields
    # (str or list[str]) subject to the local common record-page convention cap.
    # A URL used only as an identifier/search term must NOT opt in.
    record_page_url_fields: list[str] = Field(default_factory=list[str])
    idempotency: ToolIdempotency = ToolIdempotency.NONE
    timeout_seconds: float = Field(default=30, gt=0, le=600)
    max_concurrency: int = Field(default=1, ge=1, le=100)
    repetition_observation: Literal["normal", "expected_wait"] = "normal"
    # Runtime policy only. Do not charge model input tokens for this flag.
    result_mode: Literal["original", "reference"] = Field(default="original", exclude=True)
    retry: ToolRetryPolicy = Field(default_factory=ToolRetryPolicy)
    max_result_bytes: int = Field(default=65_536, ge=1_024, le=10_000_000)

    @model_validator(mode="after")
    def synchronize_legacy_idempotency_flags(self) -> ToolSpec:
        if self.side_effect_type != ToolSideEffect.NONE:
            self.has_side_effects = True
        if self.supports_idempotency and self.idempotency == ToolIdempotency.NONE:
            self.idempotency = ToolIdempotency.KEYED
        elif self.idempotency != ToolIdempotency.NONE:
            self.supports_idempotency = True
        return self


class ToolCall(BaseModel):
    """模型提出的一次结构化工具调用."""

    call_id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


# Provider adapters use this reserved marker to preserve malformed function-call
# arguments as a failed proposal. Runtime must never execute such a call.
INVALID_TOOL_ARGUMENTS_KEY = "__my_agent_invalid_json__"


class ModelInputItem(BaseModel):
    """与 Provider 无关的模型输入项.

    这是一个 tagged union: 四种形状共用一个类, 用 kind 区分.
    message 只用 role/content; tool_call 只用 call_id/name/arguments;
    tool_result 只用 call_id/name/content/is_error; reasoning 只用 content/item_id.
    不拆成多个子类, 是因为 RunState.items 需要一份同质列表, Provider adapter 再按 kind
    转成厂商 wire format.

    Pydantic 的普通构造仍然可用, 但调用方必须自己填 kind 并记住哪些字段
    该留空, 容易拼错. 因此用下面的 @classmethod 作为具名构造 / 静态工厂,
    把合法字段组合收口到对应入口. 它们不是 C# 那种类型初始化器;
    调用方式与静态方法相同: ModelInputItem.message(...), 不需要先有实例.
    第一个参数 cls 是当前类本身 (惯例名, 不是关键字). cls(...) 等价于
    ModelInputItem(...); 写成 cls 是为了子类调用时仍能得到子类实例.
    """

    kind: Literal["message", "tool_call", "tool_result", "reasoning"]
    role: Literal["system", "user", "assistant"] | None = None
    content: str | None = None
    # Local context metadata, not a provider wire parameter. Public text emitted
    # alongside tools belongs to that research turn, not a final answer boundary.
    phase: Literal["commentary"] | None = None
    # Runtime-owned recovery context; never a user message or provider wire field.
    output_continuation: bool = False
    runtime_source: Literal["repetition_hint", "summary_only", "task_plan"] | None = None
    call_id: str | None = None
    item_id: str | None = None
    name: str | None = None
    arguments: dict[str, Any] | None = None
    is_error: bool = False
    context_origin: Literal["original", "compacted_summary"] = "original"
    context_trust: Literal["original", "structure_validated_untrusted", "untrusted_external"] = (
        "original"
    )
    # 仅供本地上下文视图构造可恢复的工具结果引用; Provider adapter 不发送该字段。
    source_run_id: UUID | None = None
    # Runtime-only delivery metadata. Reducer reconstructs it from the event log.
    tool_execution_status: Literal["unknown", "not_executed"] | None = Field(
        default=None, exclude=True
    )
    tool_recovery_error: Literal["denied", "unavailable"] | None = Field(default=None, exclude=True)
    batch_omitted: bool = Field(default=False, exclude=True)
    # Local pointer to a committed compaction manifest, not original tool body text.
    context_recovery_ref: str | None = None
    # Deterministic recovery locations carried across rolling summaries, not pixels.
    context_image_refs: list[dict[str, Any]] = Field(default_factory=lambda: list[dict[str, Any]]())

    @classmethod
    def message(
        cls,
        role: Literal["system", "user", "assistant"],
        content: str,
        *,
        phase: Literal["commentary"] | None = None,
    ) -> ModelInputItem:
        """构造一条普通对话消息."""
        return cls(kind="message", role=role, content=content, phase=phase)

    @classmethod
    def tool_call(cls, call: ToolCall) -> ModelInputItem:
        """从 ToolCall 构造一条助手提出的工具调用."""
        return cls(
            kind="tool_call",
            call_id=call.call_id,
            name=call.name,
            arguments=call.arguments,
        )

    @classmethod
    def tool_result(
        cls,
        call_id: str,
        name: str,
        content: str,
        *,
        is_error: bool = False,
        context_trust: Literal["original", "untrusted_external"] = "original",
    ) -> ModelInputItem:
        """构造一条工具执行结果; is_error 区分成功与失败."""
        return cls(
            kind="tool_result",
            call_id=call_id,
            name=name,
            content=content,
            is_error=is_error,
            context_trust=context_trust,
        )

    @classmethod
    def reasoning(cls, content: str, *, item_id: str | None = None) -> ModelInputItem:
        """构造一条需要原样回传给模型的 chain-of-thought."""
        return cls(kind="reasoning", content=content, item_id=item_id)


class TokenUsage(BaseModel):
    """归一化 Token 用量, 便于跨 Provider 评测."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


class ModelProviderCapabilities(BaseModel):
    """当前 adapter 确实实现的能力, 不是厂商营销能力或授权声明。"""

    streaming: bool = False
    tool_calling: bool = False
    reasoning_effort: bool = False
    prompt_caching: bool = False


class ModelPricing(BaseModel):
    """用户提供并版本化的模型单价, 单位为 USD / 1M tokens。"""

    version: str = Field(min_length=1, max_length=100)
    input_usd_per_million_tokens: Decimal = Field(ge=0)
    output_usd_per_million_tokens: Decimal = Field(ge=0)


class ModelRoute(BaseModel):
    """显式版本化模型候选; 配置事实不包含凭据或 SDK 对象。"""

    route_id: str = Field(min_length=1, max_length=100)
    catalog_version: str = Field(min_length=1, max_length=100)
    provider: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)
    context_window_tokens: int | None = Field(default=None, ge=4_096)
    context_window_is_input_only: bool = False
    max_input_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    capabilities: ModelProviderCapabilities = Field(default_factory=ModelProviderCapabilities)
    pricing: ModelPricing | None = None
    max_task_difficulty: Literal["simple", "standard", "complex"] = "standard"
    priority: int = Field(default=100, ge=0, le=10_000)


class ModelRoutingDecision(BaseModel):
    """Router 交给 Runtime 持久化的低敏选择事实。"""

    route: ModelRoute
    reason: Literal["selected", "fallback"]
    estimated_cost_usd: Decimal | None = None
    fallback_from_route_id: str | None = None
    failure_category: str | None = None


class RunBudget(BaseModel):
    """新 Run 持久化的模型循环预算; None 表示该维度尚未配置。"""

    max_turns: int = Field(default=200, ge=1, le=200)
    max_total_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens_per_call: int | None = Field(default=None, ge=1)
    max_wall_time_seconds: float | None = Field(default=18000, gt=0)
    terminal_synthesis_enabled: bool = False
    deadline_at: datetime | None = None
    max_cost_usd: Decimal | None = Field(default=None, gt=0)
    pricing: ModelPricing | None = None
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    task_difficulty: Literal["simple", "standard", "complex"] | None = None
    require_prompt_caching: bool = False
    max_repeated_tool_calls: int = Field(default=3, ge=2, le=20)
    repetition_policy_version: Literal["legacy", "repetition_observation_v2"] = (
        "repetition_observation_v2"
    )
    repetition_hints_enabled: bool = True
    repeat_hint_threshold: int = Field(default=3, ge=2, le=20)
    repeat_hint_interval: int = Field(default=3, ge=1, le=20)
    repeat_handoff_after_hints: int = Field(default=2, ge=1, le=20)

    @model_validator(mode="before")
    @classmethod
    def migrate_repetition_config(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        value = dict(cast(dict[str, Any], value))
        if "max_repeated_tool_calls" in value:
            old = value["max_repeated_tool_calls"]
            if "repeat_hint_threshold" in value and value["repeat_hint_threshold"] != old:
                raise ValueError("Conflicting repetition threshold configuration.")
            value["repeat_hint_threshold"] = old
        return value

    @model_validator(mode="after")
    def validate_cost_budget(self) -> RunBudget:
        self.max_repeated_tool_calls = self.repeat_hint_threshold
        if self.deadline_at is not None and self.deadline_at.tzinfo is None:
            raise ValueError("deadline_at must include a timezone.")
        if self.max_cost_usd is not None and self.pricing is None:
            raise ValueError("max_cost_usd requires versioned pricing.")
        if self.max_cost_usd is not None and self.max_output_tokens_per_call is None:
            raise ValueError("max_cost_usd requires max_output_tokens_per_call.")
        return self


class ModelRequest(BaseModel):
    """核心层发给任意 ModelProvider 的统一请求."""

    model: str
    instructions: str
    items: list[ModelInputItem]
    tools: list[ToolSpec] = []
    tool_choice: Literal["auto", "none", "required"] = "auto"
    max_output_tokens: int | None = None
    output_format: Literal["text", "json_object"] = "text"
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None
    task_difficulty: Literal["simple", "standard", "complex"] = "standard"
    require_prompt_caching: bool = False
    estimated_input_tokens: int | None = Field(default=None, ge=0)
    remaining_cost_usd: Decimal | None = Field(default=None, ge=0)


class ModelResponse(BaseModel):
    """Provider 返回给 AgentLoop 的统一响应."""

    response_id: str | None = None
    stop_reason: Literal["stop", "output_limit"] = "stop"
    final_text: str | None = None
    reasoning: str | None = None
    reasoning_id: str | None = None
    tool_calls: list[ToolCall] = []
    usage: TokenUsage = Field(default_factory=TokenUsage)
    provider_metadata: dict[str, Any] = Field(default_factory=dict)


class ModelStreamEvent(BaseModel):
    """Provider 无关的模型流事件; SDK 对象不得越过 adapter 边界."""

    type: Literal["text_delta", "reasoning_delta", "completed", "route_selected", "route_fallback"]
    delta: str | None = None
    response: ModelResponse | None = None
    route_signal: ModelRoutingDecision | None = None

    @classmethod
    def text_delta(cls, delta: str) -> ModelStreamEvent:
        return cls(type="text_delta", delta=delta)

    @classmethod
    def reasoning_delta(cls, delta: str) -> ModelStreamEvent:
        return cls(type="reasoning_delta", delta=delta)

    @classmethod
    def completed(cls, response: ModelResponse) -> ModelStreamEvent:
        return cls(type="completed", response=response)

    @classmethod
    def synthesized_from(cls, response: ModelResponse) -> list[ModelStreamEvent]:
        """把非流式最终响应当成 reasoning/text delta 再加 completed."""

        events: list[ModelStreamEvent] = []
        if response.reasoning:
            events.append(cls.reasoning_delta(response.reasoning))
        if response.final_text:
            events.append(cls.text_delta(response.final_text))
        events.append(cls.completed(response))
        return events

    @classmethod
    def routed(cls, signal: ModelRoutingDecision) -> ModelStreamEvent:
        event_type = "route_fallback" if signal.reason == "fallback" else "route_selected"
        return cls(type=event_type, route_signal=signal)


class RunStatus(StrEnum):
    """Run 的有限状态集合."""

    NEW = "new"
    RUNNING = "running"
    PAUSED = "paused"
    WAITING_USER = "waiting_user"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SteeringRequest(BaseModel):
    """由 steering.requested 重建的待应用用户纠偏。"""

    request_event_id: UUID
    content: str


class ActionPreview(BaseModel):
    """由可信代码生成、与具体调用绑定的审批预览。"""

    summary: str
    details: dict[str, Any] = Field(default_factory=dict[str, Any])
    diff: str | None = None
    action_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class SessionPermissionLevel(StrEnum):
    DEFAULT = "default"
    TRUSTED = "trusted"
    FULL = "full"

    def allows(self, risk: RiskLevel) -> bool:
        if self == self.TRUSTED:
            return risk == RiskLevel.R1_WORKSPACE_WRITE
        return self == self.FULL and risk.supports_conversation_authorization


class SessionPermission(BaseModel):
    level: SessionPermissionLevel
    event_id: UUID


class ConversationToolGrant(BaseModel):
    """从 append-only 授权事件重建的会话级最小权限。"""

    grant_event_id: UUID
    tool_name: str
    tool_version: str
    risk_level: RiskLevel
    resource_scopes: list[str] = Field(default_factory=list[str])


class RunState(BaseModel):
    """由事件重放得到的当前状态, 不是独立事实源."""

    run_id: UUID
    conversation_id: UUID | None = None
    parent_run_id: UUID | None = None
    operation: str = "start"
    retry_of_run_id: UUID | None = None
    undo_of_run_id: UUID | None = None
    status: RunStatus = RunStatus.NEW
    task_planning_policy: PlanningPolicy | None = None
    plan: PlanSnapshot | None = None
    execution_phase: Literal["tools", "summary_only"] = "tools"
    summary_reason: str | None = None
    summary_evidence: dict[str, Any] = Field(default_factory=dict)
    summary_attempts: int = 0
    completion: Literal["task_completed", "handoff"] = "task_completed"
    handoff_reason: str | None = None
    model: str = ""
    instructions: str = ""
    workspace_path: str = "."
    workspace_key: str = ""
    workspace_root: str = ""
    model_capabilities: ModelProviderCapabilities | None = None
    budget: RunBudget | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    estimated_cost_usd: Decimal = Decimal(0)
    model_route_id: str | None = None
    model_route_provider: str | None = None
    model_route_model: str | None = None
    model_fallback_count: int = 0
    items: list[ModelInputItem] = []
    pending_tool_call: ToolCall | None = None
    pending_model_call_id: UUID | None = None
    pending_approval_id: UUID | None = None
    pending_approval_stage: Literal["approval", "confirmation"] | None = None
    pending_action_preview: ActionPreview | None = None
    pending_human_input: dict[str, Any] | None = None
    pending_steering: list[SteeringRequest] = []
    output: str | None = None
    partial_output: str = ""
    output_limit_calls: int = 0
    output_limit_no_progress: int = 0
    output_continuation_text: str = ""
    output_continuation_pending: bool = False
    error: str | None = None
    turns: int = 0
    last_sequence: int = 0


class ApprovalDecision(StrEnum):
    """用户对挂起工具调用的明确决定."""

    APPROVE = "approve"
    DENY = "deny"


class ApprovalScope(StrEnum):
    """一次审批的授权寿命; R1/R2 可按工具扩展到当前会话。"""

    ONCE = "once"
    CONVERSATION = "conversation"
    CONVERSATION_ALL = "conversation_all"


class ConversationMessage(BaseModel):
    """从原始运行事件投影出的用户可见消息。"""

    event_id: UUID
    run_id: UUID
    role: Literal["user", "assistant"]
    content: str
    occurred_at: datetime


class ConversationRunProjection(BaseModel):
    """单次 Run 的可重建投影, 用于 ConversationProjection 中的 runs 列表。"""

    run_id: UUID
    parent_run_id: UUID | None = None
    operation: str = "start"
    retry_of_run_id: UUID | None = None
    undo_of_run_id: UUID | None = None
    undone: bool = False
    status: RunStatus
    completion: Literal["task_completed", "handoff"] = "task_completed"
    handoff_reason: str | None = None
    model: str
    workspace_path: str = "."
    workspace_key: str = ""
    workspace_root: str = ""
    model_capabilities: ModelProviderCapabilities | None = None
    budget: RunBudget | None = None
    model_route_id: str | None = None
    model_route_provider: str | None = None
    model_route_model: str | None = None
    model_fallback_count: int = 0
    output: str | None = None
    error: str | None = None


class ConversationProjection(BaseModel):
    """由同一 conversation_id 的 AgentEvent 重建, 不是第二事实源。"""

    conversation_id: UUID
    runs: list[ConversationRunProjection] = []
    messages: list[ConversationMessage] = []
    undone_run_ids: list[UUID] = []
    session_permission: SessionPermission | None = None
    tool_grants: list[ConversationToolGrant] = Field(default_factory=list[ConversationToolGrant])

    @property
    def latest_run(self) -> ConversationRunProjection:
        if not self.runs:
            raise ValueError("Conversation has no runs.")
        return self.runs[-1]


# 兼容旧 Python 导入; 序列化结构从未包含类名。项目内部只使用上面的规范名称。
ConversationItem = ModelInputItem
ModelCapabilities = ModelProviderCapabilities
ModelRouteSignal = ModelRoutingDecision
SessionAuthorization = ConversationToolGrant
RunSummary = ConversationRunProjection
ConversationRun = ConversationRunProjection
