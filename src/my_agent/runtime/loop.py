"""Agent 的核心执行循环。

建议在看完 ``scripts/verify_phase1_conversation.py`` 和组合根后阅读本文件。它只负责推进
一次 Run, 不负责 HTTP、数据库 SQL、厂商请求格式或工具的具体业务逻辑; 所有外部能力均
通过 Protocol 注入。

主流程集中在三个层次:

* 公开入口 ``start / follow_up / retry / undo / resume``: 校验操作前置条件并写首批事件;
* ``_continue``: 建立一次 Run 的观测边界, 调用真正的状态机并记录最终状态;
* ``_continue_unobserved``: 循环执行“重建状态 -> 处理纠偏/工具 -> 检查预算 -> 组装上下文
  -> 调模型 -> 记录结果”, 直到完成、失败、取消或暂停。

阅读事件时要牢记: 本类不把内存对象当事实。任何重要状态变化都先通过 ``_record`` 或
``EventStore.append`` 持久化, 再由 reducer 应用到 RunState。这样进程在任意两条事件之间
退出, 恢复时仍能判断已经完成什么、下一步应该做什么。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from itertools import islice
from pathlib import Path
from time import monotonic
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from my_agent.application.workspace import workspace_binding_key
from my_agent.context.budget import ContextBudget
from my_agent.context.calibration import TokenUsageCalibrator
from my_agent.context.compactor import InvalidSummary, LLMContextCompactor
from my_agent.context.instructions import InstructionAssembler
from my_agent.context.media import (
    ContextMediaLimits,
    estimated_request_bytes,
    image_recovery_locations,
    image_references,
)
from my_agent.context.planning import current_plan_view, project_plan
from my_agent.context.protocol import ContextBuilder, ContextCompactor, TokenEstimator
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.context.tool_data_boundary import unwrap_tool_data
from my_agent.context.tool_delivery import (
    TOOL_BATCH_TOKENS,
    minimum_batch_tokens,
    project_tool_batches,
)
from my_agent.context.tool_result_recovery import (
    REREAD_GUIDANCE,
    SUMMARY_GUIDANCE,
    RecoveryOverflow,
    attach_notice,
    collect_manifest,
    reference_metadata,
    source_labels,
)
from my_agent.context.tool_summary import (
    PROMPT_VERSION as TOOL_SUMMARY_VERSION,
)
from my_agent.context.tool_summary import SummaryIndex, SummarySource, ToolSummary, summary_index
from my_agent.context.tool_text import decode_tool_result, render_tool_result
from my_agent.domain.context_recovery import ToolResultRecoveryManifest, source_fields
from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.domain.models import (
    INVALID_TOOL_ARGUMENTS_KEY,
    REFERENCE_TOOLS,
    ApprovalDecision,
    ApprovalScope,
    ConversationMessage,
    ModelInputItem,
    ModelPricing,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelStreamEvent,
    RiskLevel,
    RunBudget,
    RunState,
    RunStatus,
    SessionPermissionLevel,
    SourceReferenceKind,
    TokenUsage,
    ToolCall,
    ToolSpec,
)
from my_agent.models.errors import ModelProviderError, ProviderErrorKind
from my_agent.models.protocol import (
    CapabilityAwareModelProvider,
    ModelProvider,
    StreamingModelProvider,
)
from my_agent.observability.api_capture import ApiCaptureStore, SecretFilter, api_capture_scope
from my_agent.observability.protocol import NoopObservability, Observability
from my_agent.observability.semantics import (
    ACTION_DIGEST,
    APPROVAL_ID,
    APPROVAL_SPAN,
    APPROVAL_STAGE,
    ARTIFACT_BYTES,
    ARTIFACT_COUNT,
    BUDGET_DIMENSION,
    BUDGET_LIMIT,
    BUDGET_OBSERVED,
    CONTEXT_DROPPED_ITEMS,
    CONTEXT_NESTING_DEPTH,
    CONTEXT_PRIOR_AVAILABLE,
    CONTEXT_PRIOR_SELECTED,
    CONTEXT_SCOPE,
    CONTEXT_SOURCE_ITEMS,
    CONTEXT_SPAN,
    CONTEXT_TOKENS_AFTER,
    CONTEXT_TOKENS_BEFORE,
    CONTEXT_TRUST_LEVEL,
    CONTEXT_WINDOW_SPAN,
    CONVERSATION_ID,
    ESTIMATED_COST_USD,
    EVENT_SCHEMA_VERSION,
    INPUT_TOKENS,
    MODEL_CALL_ID,
    MODEL_CAPABILITY_PROMPT_CACHING,
    MODEL_CAPABILITY_REASONING_EFFORT,
    MODEL_CAPABILITY_STREAMING,
    MODEL_CAPABILITY_TOOL_CALLING,
    MODEL_FALLBACK_COUNT,
    MODEL_NAME,
    MODEL_ROUTE_CATALOG_VERSION,
    MODEL_ROUTE_ID,
    MODEL_ROUTE_PROVIDER,
    MODEL_SPAN,
    OPERATION,
    OUTPUT_TOKENS,
    POLICY_BASIS,
    POLICY_OUTCOME,
    POLICY_SPAN,
    PROVIDER_NAME,
    REASONING_EFFORT,
    RETRY_SOURCE_RUN_ID,
    RUN_ID,
    RUN_SPAN,
    RUN_STATUS,
    SOURCE_COUNT,
    STEERING_APPLIED_COUNT,
    STEERING_REQUEST_ID,
    STEERING_SPAN,
    TOOL_CALL_ID,
    TOOL_CONTRACT_VERSION,
    TOOL_MAX_RESULT_BYTES,
    TOOL_NAME,
    TOOL_RECOVERY,
    TOOL_RESULT_BYTES,
    TOOL_RESULT_TRUNCATED,
    TOOL_RISK_LEVEL,
    TOOL_SIDE_EFFECT_TYPE,
    TOOL_SPAN,
    TURN_ID,
    TURN_SPAN,
    UNDO_SPAN,
    UNDO_TARGET_RUN_ID,
)
from my_agent.policy.preview import ActionPreviewBuilder
from my_agent.policy.protocol import PolicyEngine, PolicyOutcome
from my_agent.runtime.output_recovery import continuation_prompt, join_continuation
from my_agent.runtime.planning import PlanService
from my_agent.runtime.reducer import (
    apply_run_event,
    reduce_conversation,
    reduce_permissions,
    reduce_run,
    unresolved_tool_calls,
)
from my_agent.runtime.repetition import POLICY, SUMMARY_INSTRUCTION, hint_item_text, observe
from my_agent.storage.protocol import ConcurrencyError, EventStore
from my_agent.storage.state_view import RuntimeStateReader
from my_agent.tools.builtin.planning import (
    PLAN_PROMPT,
    PLAN_TOOL_NAME,
    plan_tool_spec,
    planning_policy,
)
from my_agent.tools.executor import (
    DefaultToolExecutor,
    ToolArgumentsError,
    ToolExecutionError,
    ToolExecutionOutcome,
)
from my_agent.tools.failures import PublicToolError
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import readable_size

_RECENT_MODEL_CYCLES = 3

_TOOL_MARKUP_PREFIX = re.compile(
    r"^<[^>\n]{0,100}DSML[^>\n]{0,100}(?:tool_calls|calls|invoke)(?:\s|>)",
    re.IGNORECASE,
)


def _is_serialized_tool_invocation(text: str) -> bool:
    """Reject protocol-looking tool calls accidentally emitted as final prose."""

    compact = text.lstrip()
    return bool(_TOOL_MARKUP_PREFIX.match(compact) and "invoke name=" in compact.casefold())


def _terminal_json_answer(response: ModelResponse) -> str | None:
    """Accept only one explicit answer field from a no-tools recovery response."""

    if response.tool_calls or not response.final_text:
        return None
    try:
        parsed = json.loads(response.final_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    answer: object = cast(dict[str, Any], parsed).get("final_answer")
    if not isinstance(answer, str) or not answer.strip():
        return None
    if _is_serialized_tool_invocation(answer):
        return None
    return answer.strip()


def _terminal_task_reminder(state: RunState) -> str:
    """Keep the actual user requirements near the final answer after long tool traces.

    Only user messages from the current run qualify. Tool output and assistant
    hypotheses must never be promoted into the task. Large requests already
    remain in history; omit the duplicate instead of cutting off a constraint.
    """

    requirements = [
        item.content
        for item in state.items
        if item.kind == "message"
        and item.role == "user"
        and item.context_trust == "original"
        and item.content
        and not item.output_continuation
    ]
    text = "\n\n".join(requirements)
    review = (
        "Check the complete requested result, including every selection, relationship, "
        "transformation, and final operation. A selected object or an intermediate "
        "number is not the answer if a later clause asks about another object or "
        "combines that number with other quantities."
    )
    if text and len(text) <= 6_000:
        return f"Current user request(s), in order:\n{text}\n\n{review}"
    return review


class _RunCancelled(Exception):
    """内部控制流: 另一个写者已把 Run 置为 cancelled。"""


@dataclass(slots=True)
class _PreparedToolCall:
    call: ToolCall
    events: list[AgentEvent]
    ready: bool
    paused: bool = False


class _InsufficientReduction(ValueError):
    """A wider prefix may be able to satisfy the same request."""


def _summary_failure(error: Exception) -> dict[str, Any]:
    reason = type(error).__name__
    details: dict[str, Any] = {}
    if isinstance(error, InvalidSummary):
        reason = "summary_invalid_schema"
        details["retry_count"] = error.retries
        details["validation"] = {"output_cap_attempts": error.caps}
        details["usage"] = error.usage.model_dump(mode="json")
    elif isinstance(error, RecoveryOverflow):
        reason = "summary_recovery_overflow"
    elif isinstance(error, _InsufficientReduction):
        reason = "summary_insufficient_reduction"
    elif isinstance(error, ModelProviderError):
        reason = (
            "summary_context_window"
            if error.kind == ProviderErrorKind.CONTEXT_WINDOW
            else error.kind.value
        )
    return {"reason": reason, "error": f"{type(error).__name__}: {error}", **details}


@dataclass(slots=True)
class _V2History:
    items: list[ModelInputItem]
    raw_messages: list[ConversationMessage]
    message_by_id: dict[UUID, ConversationMessage]
    items_by_message_id: dict[UUID, list[ModelInputItem]]
    covered_message_ids: list[UUID]
    tool_summaries: SummaryIndex
    summary_event_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class _SummaryForecast:
    input_tokens: int
    input_budget: int
    model_output: int
    tool_results: int

    @property
    def required(self) -> int:
        return self.input_tokens + self.model_output + self.tool_results

    @property
    def excess(self) -> int:
        return max(0, self.required - self.input_budget)


@dataclass(frozen=True, slots=True)
class _PreparedContext:
    request: ModelRequest
    threshold: int | None
    prior: list[ModelInputItem]


@dataclass(frozen=True, slots=True)
class RunOptions:
    """单次运行的确定性边界, 防止 Agent 无限制执行."""

    workspace: Path
    task_planning_enabled: bool = False
    max_turns: int = 200
    max_total_tokens: int | None = None
    max_output_tokens_per_call: int | None = None
    max_wall_time_seconds: float | None = 18000
    model_call_timeout_seconds: float = 60.0
    terminal_synthesis_enabled: bool = False
    terminal_json_output: bool = False
    max_cost_usd: Decimal | None = None
    pricing: ModelPricing | None = None
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    task_difficulty: Literal["simple", "standard", "complex"] | None = None
    require_prompt_caching: bool = False
    max_repeated_tool_calls: int | None = None
    repetition_hints_enabled: bool = True
    repeat_hint_threshold: int = 3
    repeat_hint_interval: int = 3
    repeat_handoff_after_hints: int = 2
    compaction_threshold_tokens: int | None = 8_000
    compaction_keep_recent_items: int = 4
    context_recovery_index_max_tokens: int = 2_048
    conversation_history_max_messages: int = 20
    conversation_summary_segment_messages: int = 20
    conversation_summary_max_segments: int = 20
    context_management_v2: bool = True
    model_context_window_tokens: int = 16_384
    model_max_input_tokens: int | None = None
    model_context_window_is_input_only: bool = False

    def __post_init__(self) -> None:
        if self.max_repeated_tool_calls is not None:
            if self.repeat_hint_threshold != 3 and (
                self.repeat_hint_threshold != self.max_repeated_tool_calls
            ):
                raise ValueError("Conflicting repetition threshold configuration.")
            object.__setattr__(self, "repeat_hint_threshold", self.max_repeated_tool_calls)
        if self.max_turns < 1:
            raise ValueError("max_turns must be at least 1.")
        if not 128 <= self.context_recovery_index_max_tokens <= 10_000:
            raise ValueError("context_recovery_index_max_tokens must be between 128 and 10,000.")
        if self.max_total_tokens is not None and self.max_total_tokens < 1:
            raise ValueError("max_total_tokens must be at least 1 when configured.")
        if self.model_call_timeout_seconds <= 0:
            raise ValueError("model_call_timeout_seconds must be positive.")
        if self.max_output_tokens_per_call is not None and self.max_output_tokens_per_call < 1:
            raise ValueError("max_output_tokens_per_call must be at least 1 when configured.")
        if self.conversation_history_max_messages < 0:
            raise ValueError("conversation_history_max_messages cannot be negative.")
        if self.conversation_summary_segment_messages < 1:
            raise ValueError("conversation_summary_segment_messages must be at least 1.")
        if self.conversation_summary_max_segments < 0:
            raise ValueError("conversation_summary_max_segments cannot be negative.")
        if self.model_context_window_tokens < 4_096:
            raise ValueError("model_context_window_tokens must be at least 4,096.")
        RunBudget(
            max_turns=self.max_turns,
            max_total_tokens=self.max_total_tokens,
            max_output_tokens_per_call=self.max_output_tokens_per_call,
            max_wall_time_seconds=self.max_wall_time_seconds,
            terminal_synthesis_enabled=self.terminal_synthesis_enabled,
            max_cost_usd=self.max_cost_usd,
            pricing=self.pricing,
            reasoning_effort=self.reasoning_effort,
            task_difficulty=self.task_difficulty,
            require_prompt_caching=self.require_prompt_caching,
            max_repeated_tool_calls=self.repeat_hint_threshold,
            repeat_hint_threshold=self.repeat_hint_threshold,
            repetition_hints_enabled=self.repetition_hints_enabled,
            repeat_hint_interval=self.repeat_hint_interval,
            repeat_handoff_after_hints=self.repeat_handoff_after_hints,
        )


class AgentLoop:
    """基于 append-only event stream 的透明模型/工具循环.

    核心规则只有三个:

    1. 每一个状态变化必须先记录成事件.
    2. 当前状态不单独维护, 而是由历史事件通过 reducer 重建.
    3. 模型只能给出最终答案或提出工具调用, 是否执行工具由 PolicyEngine 决定.

    ``start`` 和 ``resume`` 都返回异步事件流, 因此 CLI、HTTP 和前端可以复用同一运行语义。
    AgentService 会把这条流消费完再返回最终视图; SSE/WebSocket 则可逐条转发给客户端。
    """

    def __init__(
        self,
        *,
        provider: ModelProvider,
        context_builder: ContextBuilder,
        registry: ToolRegistry,
        executor: DefaultToolExecutor,
        policy: PolicyEngine,
        event_store: EventStore,
        options: RunOptions,
        context_compactor: ContextCompactor | None = None,
        instruction_assembler: InstructionAssembler | None = None,
        token_estimator: TokenEstimator | None = None,
        observability: Observability | None = None,
        api_capture: ApiCaptureStore | None = None,
        now: Callable[[], datetime] | None = None,
        action_previewer: ActionPreviewBuilder | None = None,
    ) -> None:
        # 这里只保存抽象端口, 不启动后台任务。一个 AgentLoop 可顺序服务多个 Run, 而每个
        # Run 的恢复依据始终是 EventStore 中的事件, 不依赖这些成员之外的临时状态。
        self._provider = provider
        self._context_builder = context_builder
        self._registry = registry
        self._reference_tools = REFERENCE_TOOLS | {
            spec.name for spec in registry.specs() if spec.result_mode == "reference"
        }
        self._executor = executor
        self._policy = policy
        self._event_store = event_store
        # Writes and public audit reads keep complete immutable facts. Only
        # reducer/state reads avoid repeatedly decoding archived request copies.
        self._state_reader = RuntimeStateReader(event_store)
        self._options = options
        self._context_compactor = context_compactor
        self._instruction_assembler = instruction_assembler
        self._token_estimator = token_estimator or HeuristicTokenEstimator()
        self._token_calibrator = TokenUsageCalibrator()
        self._observability = observability or NoopObservability()
        self._api_capture = api_capture
        self._now = now or (lambda: datetime.now(UTC))
        self._action_previewer = action_previewer or ActionPreviewBuilder()
        self._cancel_requests: dict[UUID, asyncio.Event] = {}
        self._record_locks: dict[UUID, asyncio.Lock] = {}
        if any(spec.name == PLAN_TOOL_NAME for spec in registry.specs()):
            raise ValueError("update_plan is reserved for Runtime's internal planning control.")
        self._plans = PlanService(event_store, self._token_estimator, self._now)

    @property
    def model_capabilities(self) -> ModelProviderCapabilities:
        """返回当前 adapter 的保守能力声明。"""

        if isinstance(self._provider, CapabilityAwareModelProvider):
            return self._provider.capabilities
        return ModelProviderCapabilities(
            streaming=isinstance(self._provider, StreamingModelProvider)
        )

    @property
    def tool_specs(self) -> list[ToolSpec]:
        """返回组合根实际注册的公开 Tool Contract 快照。"""

        return [
            *self._registry.specs(),
            *([plan_tool_spec()] if self._options.task_planning_enabled else []),
        ]

    def _specs_for_state(self, state: RunState) -> list[ToolSpec]:
        if state.task_planning_policy is None:
            return self._registry.specs()
        if state.task_planning_policy != planning_policy():
            raise ValueError(
                "Persisted planning contract differs; refusing to change an active Run."
            )
        return [*self._registry.specs(), plan_tool_spec()]

    async def read_current_plan(self, run_id: UUID) -> dict[str, object]:
        """Internal state query for UI/audit; never registered as an LLM tool."""
        return await self._plans.read_current_plan(run_id)

    def _new_planning_snapshot(self) -> dict[str, Any]:
        return (
            {"task_planning_policy": planning_policy().model_dump(mode="json")}
            if self._options.task_planning_enabled
            else {}
        )

    def _capability_snapshot(self) -> dict[str, bool]:
        return cast(dict[str, bool], self.model_capabilities.model_dump(mode="json"))

    @staticmethod
    def _tool_contract_snapshot(spec: ToolSpec) -> dict[str, Any]:
        output_schema_hash = hashlib.sha256(
            json.dumps(
                spec.output_schema,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return {
            "name": spec.name,
            "version": spec.version,
            "risk_level": spec.risk_level.value,
            "side_effect_type": spec.side_effect_type.value,
            "resource_scopes": spec.resource_scopes,
            "idempotency": spec.idempotency.value,
            "timeout_seconds": spec.timeout_seconds,
            "max_concurrency": spec.max_concurrency,
            **(
                {"repetition_observation": spec.repetition_observation}
                if spec.repetition_observation != "normal"
                else {}
            ),
            "retry": spec.retry.model_dump(mode="json"),
            "max_result_bytes": spec.max_result_bytes,
            "output_schema_sha256": output_schema_hash,
            **({"result_mode": spec.result_mode} if spec.result_mode == "reference" else {}),
        }

    def _default_budget(self) -> RunBudget:
        return RunBudget(
            max_turns=self._options.max_turns,
            max_total_tokens=self._options.max_total_tokens,
            max_output_tokens_per_call=self._options.max_output_tokens_per_call,
            max_wall_time_seconds=self._options.max_wall_time_seconds,
            terminal_synthesis_enabled=self._options.terminal_synthesis_enabled,
            max_cost_usd=self._options.max_cost_usd,
            pricing=self._options.pricing,
            reasoning_effort=self._options.reasoning_effort,
            task_difficulty=self._options.task_difficulty,
            require_prompt_caching=self._options.require_prompt_caching,
            max_repeated_tool_calls=self._options.repeat_hint_threshold,
            repeat_hint_threshold=self._options.repeat_hint_threshold,
            repetition_hints_enabled=self._options.repetition_hints_enabled,
            repeat_hint_interval=self._options.repeat_hint_interval,
            repeat_handoff_after_hints=self._options.repeat_handoff_after_hints,
        )

    def _materialize_budget(self, budget: RunBudget) -> RunBudget:
        deadline = None
        if budget.max_wall_time_seconds is not None:
            deadline = self._now() + timedelta(seconds=budget.max_wall_time_seconds)
        return budget.model_copy(update={"deadline_at": deadline})

    @staticmethod
    def _budget_snapshot(budget: RunBudget) -> dict[str, Any]:
        return budget.model_dump(mode="json")

    async def _run_instructions(
        self, workspace: Path, supplied: str
    ) -> tuple[str, dict[str, object] | None]:
        if self._instruction_assembler is None:
            return (
                f"{supplied}\n\n{PLAN_PROMPT}" if self._options.task_planning_enabled else supplied
            ), None
        snapshot = await asyncio.to_thread(
            self._instruction_assembler.assemble, workspace, supplied
        )
        if not self._options.task_planning_enabled:
            return snapshot.text, snapshot.event_payload()
        text = f"{snapshot.text}\n\n{PLAN_PROMPT}"
        payload = snapshot.event_payload()
        payload["sha256"] = hashlib.sha256(text.encode()).hexdigest()
        payload["sources"] = [
            *payload["sources"],  # type: ignore[misc]
            {
                "kind": "runtime",
                "path": None,
                "version": "task-planning-v1",
                "sha256": planning_policy().prompt_sha256,
                "bytes": len(PLAN_PROMPT.encode()),
            },
        ]
        return text, payload

    async def start(
        self,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
        run_id: UUID | None = None,
        workspace: Path | None = None,
        permission_level: SessionPermissionLevel = SessionPermissionLevel.DEFAULT,
    ) -> AsyncGenerator[AgentEvent, None]:
        """创建根 Run, 写入首条事实后持续推进到终态或暂停态。

        ``run.started`` 同时保存输入、模型、指令、能力声明和物化后的预算。首轮 Run 自己就是
        ``conversation_id``, 后续追问再通过 ``parent_run_id`` 接到这条链上。
        """

        current_run_id = run_id or uuid4()
        workspace_root, workspace_path = self._resolve_workspace(workspace)
        # 调用方可以指定 run_id 以便关联外部任务, 但绝不允许覆盖已有事件流.
        if await self._event_store.load_latest(current_run_id):
            raise ValueError(f"Run {current_run_id} already exists.")
        effective_instructions, instruction_snapshot = await self._run_instructions(
            workspace_root, instructions
        )

        # run.started 保存恢复所需的最小输入. 进程退出后不依赖内存对象也能重建.
        yield await self._event_store.append(
            current_run_id,
            EventType.RUN_STARTED,
            {
                "input": user_input,
                "model": model,
                "instructions": effective_instructions,
                **self._new_planning_snapshot(),
                **(
                    {"instruction_snapshot": instruction_snapshot}
                    if instruction_snapshot is not None
                    else {}
                ),
                "workspace_path": workspace_path,
                "workspace_key": self._current_workspace_key(),
                "workspace_root": self._current_workspace_root(),
                "provider": self._provider.name,
                "model_capabilities": self._capability_snapshot(),
                "budget": self._budget_snapshot(
                    self._materialize_budget(budget or self._default_budget())
                ),
            },
            expected_sequence=0,
            conversation_id=current_run_id,
        )
        if permission_level != SessionPermissionLevel.DEFAULT:
            yield await self._record(
                current_run_id,
                EventType.SESSION_PERMISSION_SET,
                {"level": permission_level.value, "source": "user"},
            )
        async with aclosing(self._continue(current_run_id, operation="start")) as delegated_events:
            async for event in delegated_events:
                yield event

    async def resume(
        self,
        run_id: UUID,
        decision: ApprovalDecision,
        *,
        action_digest: str | None = None,
        scope: ApprovalScope = ApprovalScope.ONCE,
        denial_reason: str | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        """处理人工审批, 然后从持久化事件继续原来的 run.

        批准时执行此前挂起的工具. 拒绝时把拒绝原因作为 tool_result 回填给模型,
        让模型有机会改用低风险方案, 而不是直接把整个 run 判为失败.
        """

        if denial_reason is not None and (
            decision != ApprovalDecision.DENY
            or not denial_reason.strip()
            or len(denial_reason) > 1024
        ):
            raise ValueError("denial_reason must be 1-1024 characters and used only with DENY.")
        state = reduce_run(await self._state_reader.load(run_id), run_id=run_id)
        if (
            state.status != RunStatus.PAUSED
            or state.pending_tool_call is None
            or state.pending_approval_id is None
        ):
            raise ValueError(f"Run {run_id} is not waiting for tool approval.")
        call = state.pending_tool_call
        approval_id = state.pending_approval_id
        approval_event = next(
            event
            for event in reversed(await self._state_reader.load(run_id))
            if event.type == EventType.TOOL_APPROVAL_REQUIRED and event.approval_id == approval_id
        )
        expected_digest = approval_event.payload.get("action_digest")
        with self._observability.start_span(
            APPROVAL_SPAN,
            {
                RUN_ID: str(run_id),
                APPROVAL_ID: str(approval_id),
                APPROVAL_STAGE: state.pending_approval_stage or "approval",
                OPERATION: decision.value,
            },
        ) as approval_span:
            if isinstance(expected_digest, str):
                approval_span.set_attribute(ACTION_DIGEST, expected_digest)
        approval_expired = state.budget is not None and self._deadline_expired(state.budget)
        if (
            decision == ApprovalDecision.APPROVE
            and approval_event.schema_version >= 15
            and not approval_expired
        ):
            if not isinstance(expected_digest, str) or action_digest != expected_digest:
                raise ValueError(
                    "Approval action_digest does not match the pending action preview."
                )
            spec = self._registry.get(call.name).spec
            current_preview = self._action_previewer.build(
                spec, call, self._workspace_from_state(state)
            )
            if current_preview.action_digest != expected_digest:
                raise ValueError(
                    "The action changed after preview; request a new approval preview."
                )
        if (
            decision == ApprovalDecision.APPROVE
            and not approval_expired
            and (scope != ApprovalScope.ONCE)
        ):
            spec = self._registry.get(call.name).spec
            if not spec.risk_level.supports_conversation_authorization:
                raise ValueError("Conversation authorization is limited to R1/R2 tools.")
            if approval_event.schema_version < 15:
                raise ValueError("Conversation authorization requires a verified preview.")

        if approval_expired:
            yield await self._record(
                run_id,
                EventType.TOOL_DENIED,
                {
                    "call": call.model_dump(mode="json"),
                    "reason": "Run deadline expired before approval was applied.",
                },
                approval_id=approval_id,
            )
        elif decision == ApprovalDecision.DENY:
            yield await self._record(
                run_id,
                EventType.TOOL_DENIED,
                {
                    "call": call.model_dump(mode="json"),
                    "reason": denial_reason or "Denied by user.",
                    **({"source": "reviewer"} if denial_reason is not None else {}),
                },
                approval_id=approval_id,
            )
        else:
            yield await self._record(
                run_id,
                EventType.TOOL_APPROVED,
                {
                    "call": call.model_dump(mode="json"),
                    "source": "user",
                    "stage": state.pending_approval_stage or "approval",
                    "action_digest": expected_digest,
                    "scope": scope.value,
                },
                approval_id=approval_id,
            )
            spec = self._registry.get(call.name).spec
            if (
                spec.risk_level == RiskLevel.R3_DESTRUCTIVE
                and state.pending_approval_stage != "confirmation"
            ):
                confirmation_id = uuid4()
                preview = self._action_previewer.build(
                    spec, call, self._workspace_from_state(state)
                )
                yield await self._record(
                    run_id,
                    EventType.TOOL_APPROVAL_REQUIRED,
                    {
                        "call": call.model_dump(mode="json"),
                        "reason": "R3 action requires a second explicit confirmation.",
                        "stage": "confirmation",
                        "preview": preview.model_dump(mode="json"),
                        "action_digest": preview.action_digest,
                        "contract": self._tool_contract_snapshot(spec),
                    },
                    approval_id=confirmation_id,
                    sensitivity=SensitivityLevel.RESTRICTED,
                )
                yield await self._record(
                    run_id,
                    EventType.RUN_PAUSED,
                    {
                        "reason": "r3_confirmation_required",
                        "call_id": call.call_id,
                        "stage": "confirmation",
                    },
                    approval_id=confirmation_id,
                )
                return
            if scope == ApprovalScope.CONVERSATION_ALL:
                yield await self._record(
                    run_id,
                    EventType.SESSION_PERMISSION_SET,
                    {
                        "level": SessionPermissionLevel.FULL.value,
                        "source": "user",
                        "source_approval_id": str(approval_id),
                    },
                )
            elif scope == ApprovalScope.CONVERSATION:
                yield await self._record(
                    run_id,
                    EventType.AUTHORIZATION_GRANTED,
                    {
                        "tool_name": spec.name,
                        "tool_version": spec.version,
                        "risk_level": spec.risk_level.value,
                        "resource_scopes": sorted(spec.resource_scopes),
                        "source_approval_id": str(approval_id),
                    },
                )
            async with aclosing(self._execute_call(run_id, call)) as delegated_events:
                async for event in delegated_events:
                    yield event

        # 无论批准还是拒绝, 后续都重新进入同一个循环, 不复制另一套恢复逻辑.
        async with aclosing(self._continue(run_id, operation="resume")) as delegated_events:
            async for event in delegated_events:
                yield event

    async def continue_human(self, run_id: UUID) -> AsyncGenerator[AgentEvent, None]:
        """Explicit user continuation, not approval and never a tool replay."""
        state = reduce_run(await self._state_reader.load(run_id), run_id=run_id)
        if state.status != RunStatus.WAITING_USER or state.pending_human_input is None:
            raise ValueError("Run is not waiting for browser handoff.")
        budget = state.budget or self._default_budget()
        if self._deadline_expired(budget):
            async for event in self._emit_budget_exhausted(
                run_id,
                dimension="wall_time_seconds",
                limit=budget.max_wall_time_seconds or 1,
                observed=self._wall_time_observed(budget),
            ):
                yield event
            return
        request = state.pending_human_input
        context = ToolExecutionContext(
            run_id=run_id,
            conversation_id=state.conversation_id,
            workspace=await self._workspace_for_run(run_id),
        )
        try:
            async with asyncio.timeout(self._remaining_wall_time(budget)):
                output = await self._executor.resume_human(request, context)
            is_error = False
        except PublicToolError as error:
            output = {
                "error": str(error),
                "source_response": (
                    error.source_response.model_dump(mode="json") if error.source_response else None
                ),
            }
            is_error = True
        except TimeoutError:
            async for event in self._emit_budget_exhausted(
                run_id,
                dimension="wall_time_seconds",
                limit=budget.max_wall_time_seconds or 1,
                observed=self._wall_time_observed(budget),
            ):
                yield event
            return
        yield await self._event_store.append(
            run_id,
            EventType.HUMAN_INPUT_RESUMED,
            {
                "request_event_id": request["event_id"],
                "page_id": request["request"]["page_id"],
                "output": json.dumps(output, ensure_ascii=False),
                "is_error": is_error,
                "call": {
                    "call_id": f"human-read-{request['event_id']}",
                    "name": "browser_render",
                    "arguments": {"page_id": request["request"]["page_id"]},
                },
                "output_format": "complete-v1",
            },
            expected_sequence=state.last_sequence,
            conversation_id=state.conversation_id,
        )
        async with aclosing(self._continue(run_id, operation="continue_human")) as delegated_events:
            async for event in delegated_events:
                yield event

    async def recover(self, run_id: UUID) -> AsyncGenerator[AgentEvent, None]:
        """继续一个因进程退出而停在 running 状态的持久化 run."""

        events = await self._state_reader.load(run_id)
        if not events:
            raise KeyError(f"Run {run_id} was not found.")
        state = reduce_run(events, run_id=run_id)
        if state.status != RunStatus.RUNNING:
            raise ValueError(f"Run {run_id} is not recoverable from {state.status.value}.")
        if state.pending_model_call_id is not None:
            yield await self._record(
                run_id,
                EventType.MODEL_FAILED,
                {
                    "error": "Model call was interrupted before a durable result was recorded.",
                    "category": "interrupted",
                    "retryable": True,
                },
                model_call_id=state.pending_model_call_id,
            )
        if state.pending_approval_id is not None:
            yield await self._record(
                run_id,
                EventType.RUN_PAUSED,
                {
                    "reason": "tool_approval_required",
                    "call_id": state.pending_tool_call.call_id
                    if state.pending_tool_call is not None
                    else "",
                    "recovered": True,
                },
                approval_id=state.pending_approval_id,
            )
            return
        async with aclosing(self._continue(run_id, operation="recover")) as delegated_events:
            async for event in delegated_events:
                yield event

    async def cancel(self, run_id: UUID) -> AgentEvent:
        """持久化用户取消; 重复取消返回同一事实, 不创建第二个终态."""

        while True:
            events = await self._state_reader.load(run_id)
            if not events:
                self._cancel_requests.pop(run_id, None)
                raise KeyError(f"Run {run_id} was not found.")
            state = reduce_run(events, run_id=run_id)
            if state.status == RunStatus.CANCELLED:
                self._cancel_requests.setdefault(run_id, asyncio.Event()).set()
                return next(
                    event for event in reversed(events) if event.type == EventType.RUN_CANCELLED
                )
            if state.status in {RunStatus.COMPLETED, RunStatus.FAILED}:
                self._cancel_requests.pop(run_id, None)
                raise ValueError(f"Run {run_id} cannot be cancelled from {state.status.value}.")
            if self._tool_execution_active(events):
                raise ValueError(
                    f"Run {run_id} cannot be cancelled while a tool execution is active."
                )
            try:
                event = await self._event_store.append(
                    run_id,
                    EventType.RUN_CANCELLED,
                    {"reason": "requested_by_user"},
                    expected_sequence=events[-1].sequence,
                    conversation_id=events[0].resolved_conversation_id,
                )
            except ConcurrencyError:
                continue
            self._cancel_requests.setdefault(run_id, asyncio.Event()).set()
            return event

    async def steer(self, run_id: UUID, user_input: str) -> AgentEvent:
        """持久化用户纠偏, 并由执行循环在下一安全点应用。

        这里不直接修改正在发送或执行的请求, 只追加 ``steering.requested``。主循环会在没有
        未完成工具调用、且即将再次调用模型之前, 把所有待处理请求合并为
        ``steering.applied``。因此已经产生的输出和副作用不会被伪装成“从未发生”。
        """

        if not user_input.strip():
            raise ValueError("Steering input cannot be empty.")
        with self._observability.start_span(
            STEERING_SPAN,
            {RUN_ID: str(run_id), OPERATION: "steer"},
        ) as steering_span:
            while True:
                events = await self._state_reader.load(run_id)
                if not events:
                    raise KeyError(f"Run {run_id} was not found.")
                state = reduce_run(events, run_id=run_id)
                if state.status not in {RunStatus.RUNNING, RunStatus.PAUSED}:
                    raise ValueError(
                        f"Run {run_id} cannot accept steering from {state.status.value}."
                    )
                if state.operation == "undo":
                    raise ValueError("Undo control runs cannot accept steering.")
                try:
                    event = await self._event_store.append(
                        run_id,
                        EventType.STEERING_REQUESTED,
                        {"input": user_input},
                        expected_sequence=events[-1].sequence,
                        conversation_id=events[0].resolved_conversation_id,
                    )
                except ConcurrencyError:
                    continue
                steering_span.set_attribute(STEERING_REQUEST_ID, str(event.id))
                steering_span.set_attribute(RUN_STATUS, state.status.value)
                return event

    async def retry(
        self, run_id: UUID, *, new_run_id: UUID | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        """以相同输入和配置创建新的子 Run, 不改写或复用源 Run。

        Retry 的语义是“复制任务配置后重新执行”, 不是把源 Run 状态改回 running。新 Run 用
        ``parent_run_id`` 和 ``retry_of_run_id`` 指向源 Run, 并产生新的模型调用关联 ID。
        为避免不确定副作用, 执行过工具或包含 Steering 的 Run 不允许走同输入重试。
        """

        source_events = await self._state_reader.load(run_id)
        if not source_events:
            raise KeyError(f"Run {run_id} was not found.")
        source = reduce_run(source_events, run_id=run_id)
        if source.status not in {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            raise ValueError(f"Run {run_id} cannot be retried from {source.status.value}.")
        if source.operation == "undo":
            raise ValueError("Undo control runs cannot be retried.")
        if source.operation in {"session_permission", "authorization_revoke"}:
            raise ValueError("Permission changes cannot be retried.")
        self._reject_control_after_tool_execution(source_events, operation="retry")
        if any(
            event.type in {EventType.STEERING_REQUESTED, EventType.STEERING_APPLIED}
            for event in source_events
        ):
            raise ValueError(
                "Runs with steering cannot use same-input retry; submit a follow-up instead."
            )
        conversation_id = source_events[0].resolved_conversation_id
        conversation = reduce_conversation(
            await self._state_reader.load_conversation(conversation_id),
            conversation_id=conversation_id,
        )
        if conversation.latest_run.run_id != run_id:
            raise ValueError("Only the latest conversation run can be retried.")
        workspace_key = self._continue_workspace_key(source.workspace_key)
        workspace_root = self._continue_workspace_root(source.workspace_root)
        current_run_id = new_run_id or uuid4()
        if await self._event_store.load_latest(current_run_id):
            raise ValueError(f"Run {current_run_id} already exists.")
        started = await self._event_store.append(
            current_run_id,
            EventType.RUN_STARTED,
            {
                "input": str(source_events[0].payload["input"]),
                "model": source.model,
                "instructions": source.instructions,
                **(
                    {"task_planning_policy": source.task_planning_policy.model_dump(mode="json")}
                    if source.task_planning_policy
                    else {}
                ),
                **(
                    {"instruction_snapshot": source_events[0].payload["instruction_snapshot"]}
                    if "instruction_snapshot" in source_events[0].payload
                    else {}
                ),
                "workspace_path": source.workspace_path,
                "workspace_key": workspace_key,
                "workspace_root": workspace_root,
                "provider": self._provider.name,
                "operation": "retry",
                "retry_of_run_id": str(run_id),
                "model_capabilities": self._capability_snapshot(),
                "budget": self._budget_snapshot(
                    self._materialize_budget(source.budget or self._default_budget())
                ),
            },
            expected_sequence=0,
            conversation_id=conversation_id,
            parent_run_id=run_id,
        )
        yield started
        yield await self._record(
            current_run_id,
            EventType.RUN_RETRY_STARTED,
            {"source_run_id": str(run_id)},
        )
        async with aclosing(self._continue(current_run_id, operation="retry")) as delegated_events:
            async for event in delegated_events:
                yield event

    async def undo(
        self, conversation_id: UUID, *, new_run_id: UUID | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        """追加上下文撤销控制 Run, 不删除历史, 也不声称回滚外部副作用。

        实现上会找到最近一个尚未撤销的普通 Run, 然后追加一个只有三条事件的控制 Run:
        ``run.started -> conversation.undo_applied -> run.completed``。Reducer 重建会话时据此
        跳过目标 Run 的消息, 但审计仍可看到目标 Run 和撤销动作的完整事实。
        """

        conversation_events = await self._state_reader.load_conversation(conversation_id)
        if not conversation_events:
            raise KeyError(f"Conversation {conversation_id} was not found.")
        projection = reduce_conversation(conversation_events, conversation_id=conversation_id)
        latest = projection.latest_run
        if latest.status not in {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            raise ValueError(
                f"Conversation {conversation_id} cannot be undone while its latest run is "
                f"{latest.status.value}."
            )
        target = next(
            (
                run
                for run in reversed(projection.runs)
                if run.operation not in {"undo", "session_permission", "authorization_revoke"}
                and not run.undone
            ),
            None,
        )
        if target is None:
            raise ValueError("Conversation has no remaining run to undo.")
        target_events = await self._state_reader.load(target.run_id)
        self._reject_control_after_tool_execution(target_events, operation="undo")
        target_state = reduce_run(target_events, run_id=target.run_id)
        workspace_key = self._continue_workspace_key(target_state.workspace_key)
        workspace_root = self._continue_workspace_root(target_state.workspace_root)
        current_run_id = new_run_id or uuid4()
        if await self._event_store.load_latest(current_run_id):
            raise ValueError(f"Run {current_run_id} already exists.")
        with self._observability.start_span(
            UNDO_SPAN,
            {
                RUN_ID: str(current_run_id),
                CONVERSATION_ID: str(conversation_id),
                UNDO_TARGET_RUN_ID: str(target.run_id),
                OPERATION: "undo",
            },
        ):
            started = await self._event_store.append(
                current_run_id,
                EventType.RUN_STARTED,
                {
                    "input": "",
                    "model": target_state.model,
                    "instructions": target_state.instructions,
                    **(
                        {"instruction_snapshot": target_events[0].payload["instruction_snapshot"]}
                        if "instruction_snapshot" in target_events[0].payload
                        else {}
                    ),
                    "workspace_path": target_state.workspace_path,
                    "workspace_key": workspace_key,
                    "workspace_root": workspace_root,
                    "provider": self._provider.name,
                    "operation": "undo",
                    "undo_of_run_id": str(target.run_id),
                },
                expected_sequence=0,
                conversation_id=conversation_id,
                parent_run_id=latest.run_id,
            )
            applied = await self._event_store.append(
                current_run_id,
                EventType.CONVERSATION_UNDO_APPLIED,
                {"target_run_id": str(target.run_id), "scope": "conversation_context"},
                expected_sequence=1,
                conversation_id=conversation_id,
            )
            completed = await self._event_store.append(
                current_run_id,
                EventType.RUN_COMPLETED,
                {"output": ""},
                expected_sequence=2,
                conversation_id=conversation_id,
            )
        yield started
        yield applied
        yield completed

    def revoke_authorization(
        self,
        conversation_id: UUID,
        grant_event_id: UUID,
        *,
        new_run_id: UUID | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        return self._change_permissions(conversation_id, grant_event_id, new_run_id=new_run_id)

    def set_session_permission(
        self,
        conversation_id: UUID,
        level: SessionPermissionLevel,
    ) -> AsyncGenerator[AgentEvent, None]:
        return self._change_permissions(conversation_id, level)

    async def _change_permissions(
        self,
        conversation_id: UUID,
        change: UUID | SessionPermissionLevel,
        *,
        new_run_id: UUID | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        """Record a user-selected level or revoke one active tool grant."""

        conversation_events = await self._state_reader.load_conversation(conversation_id)
        if not conversation_events:
            raise KeyError(f"Conversation {conversation_id} was not found.")
        projection = reduce_conversation(conversation_events, conversation_id=conversation_id)
        latest = projection.latest_run
        if latest.status not in {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            raise ValueError("Permissions cannot change while the conversation is active.")
        if isinstance(change, UUID):
            if not any(grant.grant_event_id == change for grant in projection.tool_grants):
                raise ValueError("The conversation authorization is not active.")
            operation = "authorization_revoke"
            event_type = EventType.AUTHORIZATION_REVOKED
            payload = {"grant_event_id": str(change), "source": "user"}
        else:
            operation = "session_permission"
            event_type = EventType.SESSION_PERMISSION_SET
            payload = {"level": change.value, "source": "user"}
        latest_events = await self._state_reader.load(latest.run_id)
        latest_state = reduce_run(latest_events, run_id=latest.run_id)
        workspace_key = self._continue_workspace_key(latest_state.workspace_key)
        workspace_root = self._continue_workspace_root(latest_state.workspace_root)
        current_run_id = new_run_id or uuid4()
        started = await self._event_store.append(
            current_run_id,
            EventType.RUN_STARTED,
            {
                "input": "",
                "model": latest_state.model,
                "instructions": latest_state.instructions,
                **(
                    {"instruction_snapshot": latest_events[0].payload["instruction_snapshot"]}
                    if "instruction_snapshot" in latest_events[0].payload
                    else {}
                ),
                "workspace_path": latest_state.workspace_path,
                "workspace_key": workspace_key,
                "workspace_root": workspace_root,
                "provider": self._provider.name,
                "operation": operation,
            },
            expected_sequence=0,
            conversation_id=conversation_id,
            parent_run_id=latest.run_id,
        )
        changed = await self._event_store.append(
            current_run_id,
            event_type,
            payload,
            expected_sequence=1,
            conversation_id=conversation_id,
        )
        completed = await self._event_store.append(
            current_run_id,
            EventType.RUN_COMPLETED,
            {"output": ""},
            expected_sequence=2,
            conversation_id=conversation_id,
        )
        yield started
        yield changed
        yield completed

    async def compact(
        self,
        conversation_id: UUID,
        *,
        new_run_id: UUID | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        """Explicitly merge one old raw segment into the rolling conversation summary."""

        conversation_events = await self._state_reader.load_conversation(conversation_id)
        if not conversation_events:
            raise KeyError(f"Conversation {conversation_id} was not found.")
        projection = reduce_conversation(conversation_events, conversation_id=conversation_id)
        latest = projection.latest_run
        if latest.status not in {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            raise ValueError("Conversation cannot be compacted while its latest run is active.")
        latest_events = await self._state_reader.load(latest.run_id)
        latest_state = reduce_run(latest_events, run_id=latest.run_id)
        workspace_key = self._continue_workspace_key(latest_state.workspace_key)
        workspace_root = self._continue_workspace_root(latest_state.workspace_root)
        current_run_id = new_run_id or uuid4()
        if await self._event_store.load_latest(current_run_id):
            raise ValueError(f"Run {current_run_id} already exists.")
        started = await self._event_store.append(
            current_run_id,
            EventType.RUN_STARTED,
            {
                "input": "",
                "model": latest_state.model,
                "instructions": latest_state.instructions,
                **(
                    {"instruction_snapshot": latest_events[0].payload["instruction_snapshot"]}
                    if "instruction_snapshot" in latest_events[0].payload
                    else {}
                ),
                "workspace_path": latest_state.workspace_path,
                "workspace_key": workspace_key,
                "workspace_root": workspace_root,
                "provider": self._provider.name,
                "operation": "compact",
            },
            expected_sequence=0,
            conversation_id=conversation_id,
            parent_run_id=latest.run_id,
        )
        yield started
        if self._options.context_management_v2:
            history = await self._prior_conversation_messages_v2(
                current_run_id, run_events=[started]
            )
            await self._v2_compact_prior(current_run_id, history)
            emitted = await self._state_reader.load_after(current_run_id, started.sequence)
        else:
            _, emitted = await self._prior_conversation_messages(
                current_run_id, run_events=[started]
            )
        for event in emitted:
            yield event
        failure = next(
            (e.payload for e in reversed(emitted) if e.type == EventType.CONTEXT_COMPACTION_FAILED),
            None,
        )
        if failure:
            reason = failure.get("reason", "summary_failed")
            yield await self._record(
                current_run_id,
                EventType.RUN_FAILED,
                {
                    "reason": reason,
                    "error": f"{reason}: {failure['error']}",
                    "retry_count": failure.get("retry_count", 0),
                },
            )
            return
        compacted_segments = sum(
            event.type == EventType.CONVERSATION_CONTEXT_COMPACTED for event in emitted
        )
        completed = await self._record(
            current_run_id,
            EventType.RUN_COMPLETED,
            {"output": "", "compacted_segments": compacted_segments},
        )
        yield completed

    async def follow_up(
        self,
        conversation_id: UUID,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
        run_id: UUID | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        """在已停止的 Conversation 尾部追加用户消息并启动独立 Run。

        先重建会话以确认末 Run 已处于终态, 再将新 Run 的 ``parent_run_id`` 指向它。历史消息
        不复制到 ``run.started``; 进入主循环后由 ``_prior_conversation_messages`` 统一选择
        摘要段和近期原始消息, 避免不同入口形成不同上下文规则。
        """

        conversation_events = await self._state_reader.load_conversation(conversation_id)
        if not conversation_events:
            raise KeyError(f"Conversation {conversation_id} was not found.")
        conversation = reduce_conversation(conversation_events, conversation_id=conversation_id)
        latest = conversation.latest_run
        if latest.status not in {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            raise ValueError(
                f"Conversation {conversation_id} cannot accept a follow-up while its latest "
                f"run is {latest.status.value}."
            )
        workspace_key = self._continue_workspace_key(latest.workspace_key)
        workspace_root = self._continue_workspace_root(latest.workspace_root)
        run_workspace = self._resolve_workspace(self._options.workspace / latest.workspace_path)[0]

        current_run_id = run_id or uuid4()
        if await self._event_store.load_latest(current_run_id):
            raise ValueError(f"Run {current_run_id} already exists.")
        effective_instructions, instruction_snapshot = await self._run_instructions(
            run_workspace, instructions
        )
        yield await self._event_store.append(
            current_run_id,
            EventType.RUN_STARTED,
            {
                "input": user_input,
                "model": model,
                "instructions": effective_instructions,
                **self._new_planning_snapshot(),
                **(
                    {"instruction_snapshot": instruction_snapshot}
                    if instruction_snapshot is not None
                    else {}
                ),
                "workspace_path": latest.workspace_path,
                "workspace_key": workspace_key,
                "workspace_root": workspace_root,
                "provider": self._provider.name,
                "operation": "follow_up",
                "model_capabilities": self._capability_snapshot(),
                "budget": self._budget_snapshot(
                    self._materialize_budget(budget or self._default_budget())
                ),
            },
            expected_sequence=0,
            conversation_id=conversation_id,
            parent_run_id=latest.run_id,
        )
        async with aclosing(
            self._continue(current_run_id, operation="follow_up")
        ) as delegated_events:
            async for event in delegated_events:
                yield event

    async def _continue(self, run_id: UUID, *, operation: str) -> AsyncGenerator[AgentEvent, None]:
        """在 Run Span 内推进状态机, 并保证 Telemetry 不参与业务状态判断。

        本层主要负责观测: 把 conversation、能力、重试源、预算耗尽原因和最终状态写入 Span。
        真正决定下一步动作的是 ``_continue_unobserved``; 即使 Observability 使用空实现,
        Run 的事件和结果也必须完全相同。
        """

        # Read persisted facts first; they are the observation baseline for this continuation.
        # Resolve correlation fields from facts so the span never depends on process-local caches.
        initial_events = await self._state_reader.load(run_id)
        if not initial_events:
            raise KeyError(f"Run {run_id} was not found.")
        conversation_id = initial_events[0].resolved_conversation_id
        latest_approval_id = next(
            (event.approval_id for event in reversed(initial_events) if event.approval_id),
            None,
        )

        # One _continue call owns one Run span. Stable entry attributes are available now;
        # dynamic outcomes such as budgets, steering, and terminal status are added later.
        with self._observability.start_span(
            RUN_SPAN,
            {
                RUN_ID: str(run_id),
                CONVERSATION_ID: str(conversation_id),
                EVENT_SCHEMA_VERSION: initial_events[-1].schema_version,
                OPERATION: operation,
                PROVIDER_NAME: self._provider.name,
            },
        ) as run_span:
            # Retry source, model capabilities, and approval IDs already exist in the initial
            # facts. reduce_run only replays those facts and produces no business action.
            retry_source = initial_events[0].payload.get("retry_of_run_id")
            if retry_source is not None:
                run_span.set_attribute(RETRY_SOURCE_RUN_ID, str(retry_source))
            capabilities = reduce_run(initial_events, run_id=run_id).model_capabilities
            if capabilities is not None:
                run_span.set_attribute(MODEL_CAPABILITY_STREAMING, capabilities.streaming)
                run_span.set_attribute(MODEL_CAPABILITY_TOOL_CALLING, capabilities.tool_calling)
                run_span.set_attribute(
                    MODEL_CAPABILITY_REASONING_EFFORT, capabilities.reasoning_effort
                )
                run_span.set_attribute(MODEL_CAPABILITY_PROMPT_CACHING, capabilities.prompt_caching)
            if latest_approval_id is not None:
                run_span.set_attribute(APPROVAL_ID, str(latest_approval_id))
            steering_applied_count = 0

            # _continue_unobserved remains the state machine. This layer only observes emitted
            # events, aggregates span attributes, and yields the same events unchanged.
            try:
                async with aclosing(
                    self._continue_unobserved(run_id, initial_events=initial_events)
                ) as delegated_events:
                    async for event in delegated_events:
                        if event.type == EventType.STEERING_APPLIED:
                            steering_applied_count += int(event.payload.get("count", 0))
                        elif event.type == EventType.RUN_BUDGET_EXHAUSTED:
                            run_span.set_attribute(
                                BUDGET_DIMENSION, str(event.payload["dimension"])
                            )
                            run_span.set_attribute(BUDGET_LIMIT, float(event.payload["limit"]))
                            run_span.set_attribute(
                                BUDGET_OBSERVED, float(event.payload["observed"])
                            )
                        yield event
            except _RunCancelled:
                # Cancellation is already persisted as run.cancelled. This internal exception
                # only unwinds nested calls and must not become run.failed or escape to callers.
                pass
            except Exception as error:
                run_span.set_error(type(error).__name__)
                raise

            # initial_events is an entry snapshot. Replay it, then apply facts appended after its
            # cursor to obtain the exact RunState at the end of this span.
            final_state = reduce_run(initial_events, run_id=run_id)
            for event in await self._state_reader.load_after(run_id, final_state.last_sequence):
                apply_run_event(final_state, event)
            run_span.set_attribute(RUN_STATUS, final_state.status.value)
            run_span.set_attribute("agent.run.completion", final_state.completion)
            if final_state.handoff_reason:
                run_span.set_attribute("agent.run.handoff_reason", final_state.handoff_reason)
            run_span.set_attribute(STEERING_APPLIED_COUNT, steering_applied_count)

            # Drop cancellation state only after an irreversible terminal event. Paused or
            # running work may still continue in a later call.
            if final_state.status in {
                RunStatus.COMPLETED,
                RunStatus.FAILED,
                RunStatus.CANCELLED,
            }:
                self._cancel_requests.pop(run_id, None)

    async def _continue_unobserved(
        self, run_id: UUID, *, initial_events: list[AgentEvent]
    ) -> AsyncGenerator[AgentEvent, None]:
        """推进核心状态机, 直到完成、失败、取消或需要人工批准。

        每轮 ``while`` 的阅读顺序如下:

        1. 从新事件刷新 RunState, 终态或暂停态立即退出;
        2. 在安全点应用 Steering, 或优先处理尚无结果的工具调用;
        3. 检查时间、能力、轮次、Token 和费用预算;
        4. 选择会话历史, 必要时压缩或丢弃最旧上下文;
        5. 先记录 context/turn/model started, 再向 Provider 发请求;
        6. 将路由信号和文本增量实时写成事件, 最后记录规范化模型响应;
        7. 有工具调用则回到循环顶部执行工具; 有最终文本则完成 Run。

        首次从完整事件重建, 随后只读取游标后的新事实并增量应用。投影随时可丢弃并从
        AgentEvent 重建, 不成为第二事实源。
        """

        run_events = list(initial_events)
        state: RunState = reduce_run(run_events, run_id=run_id)
        context_retry_count = sum(
            1
            for event in run_events
            if event.type == EventType.TURN_COMPLETED
            and event.payload.get("outcome") == "context_retry"
        )
        transient_retry_count = sum(
            1
            for event in run_events
            if event.type == EventType.TURN_COMPLETED
            and event.payload.get("outcome") == "transient_retry"
        )
        context_retry_limit: int | None = None
        force_terminal = (
            state.budget or self._default_budget()
        ).terminal_synthesis_enabled and any(
            event.type == EventType.TURN_COMPLETED
            and event.payload.get("outcome") == "terminal_reserve"
            for event in run_events
        )
        if context_retry_count:
            earlier_inputs: list[int] = []
            for event in run_events:
                candidate_input: Any = event.payload.get("estimated_input_tokens")
                if event.type == EventType.CONTEXT_WINDOW_SELECTED and isinstance(
                    candidate_input, int
                ):
                    earlier_inputs.append(candidate_input)
            if earlier_inputs:
                prior_input: int = earlier_inputs[-1]
                context_retry_limit = int(max(1, prior_input - max(256, prior_input // 10)))
        v2_history: _V2History | None = None
        if self._options.context_management_v2:
            v2_history = await self._prior_conversation_messages_v2(run_id, run_events=run_events)
            prior_messages, context_setup_events = v2_history.items, []
        else:
            prior_messages, context_setup_events = await self._prior_conversation_messages(
                run_id, run_events=run_events
            )
        for event in context_setup_events:
            yield event
        if context_setup_events:
            await self._refresh_projection(run_id, state, run_events)
        while True:
            await self._refresh_projection(run_id, state, run_events)

            # 终态和暂停态都不能偷偷继续执行. 恢复只能通过公开 resume 入口发生.
            if state.status in {
                RunStatus.COMPLETED,
                RunStatus.FAILED,
                RunStatus.CANCELLED,
                RunStatus.PAUSED,
                RunStatus.WAITING_USER,
            }:
                return

            # 模型已经提出但还没有 tool_result 的调用必须优先处理. 这也让进程在
            # model.completed 后崩溃时, 重启后可以从未完成工具处继续.
            unresolved = unresolved_tool_calls(state)
            budget = state.budget or self._default_budget()
            repetition_policy = budget.repetition_policy_version if state.budget else "legacy"
            repetition = observe(run_events)
            observation_enabled = repetition_policy == POLICY and budget.repetition_hints_enabled
            deadline_expired = self._deadline_expired(budget)
            if state.pending_steering and not unresolved:
                # Steering 只能在“没有工具悬空、下一步尚未调用模型”的边界生效。这就是验收
                # 脚本检查的 safe_point=before_model。
                yield await self._record(
                    run_id,
                    EventType.STEERING_APPLIED,
                    {
                        "request_event_ids": [
                            str(request.request_event_id) for request in state.pending_steering
                        ],
                        "count": len(state.pending_steering),
                        "safe_point": "before_model",
                    },
                )
                continue
            if unresolved:
                # Check before dispatch, including the sequential / approval path.
                minimum = minimum_batch_tokens(
                    unresolved, run_id, self._token_estimator, state.model
                )
                if minimum > TOOL_BATCH_TOKENS:
                    async for event in self._emit_budget_exhausted(
                        run_id,
                        dimension="tool_result_batch",
                        limit=TOOL_BATCH_TOKENS,
                        observed=minimum,
                    ):
                        yield event
                    return
                triggers = repetition.trigger(unresolved, budget) if observation_enabled else []
                if state.execution_phase == "summary_only":
                    for call in unresolved:
                        started = any(
                            e.type == EventType.TOOL_STARTED
                            and e.payload["call"]["call_id"] == call.call_id
                            for e in run_events
                        )
                        yield await self._record(
                            run_id,
                            EventType.TOOL_FAILED,
                            {
                                "call": call.model_dump(mode="json"),
                                "output": (
                                    "Execution outcome unknown; no replay in summary phase."
                                    if started
                                    else "Not executed: tools disabled for summary."
                                ),
                                "execution_status": "unknown" if started else "not_executed",
                                "error_code": "summary_only",
                            },
                        )
                        if started:
                            yield await self._record(
                                run_id,
                                EventType.RUN_FAILED,
                                {
                                    "error": (
                                        "Cannot complete summary with an unresolved started tool."
                                    ),
                                },
                            )
                            return
                    continue
                if triggers and not self._tool_execution_active(run_events):
                    summary_event = await self._record_boundary(
                        state,
                        EventType.RUN_SUMMARY_REQUESTED,
                        {
                            "reason": "repeated_tool_calls",
                            "policy_version": POLICY,
                            "trigger_signatures": triggers,
                            "delivered_hint_ids": sorted(
                                {
                                    hint
                                    for key in triggers
                                    for hint in repetition.streaks[key].delivered
                                }
                            ),
                            "decision_turn_id": (
                                str(repetition.decision.id) if repetition.decision else None
                            ),
                            "call_ids": [call.call_id for call in unresolved],
                        },
                    )
                    if summary_event is not None:
                        yield summary_event
                    continue
                # MODEL_COMPLETED 已把 tool_calls 写成事实; 即使进程此时退出, 恢复后也会再次
                # 发现这些 unresolved calls, 而不会重复请求模型。
                tool_active = self._tool_execution_active(run_events)
                if deadline_expired and not tool_active:
                    async for event in self._emit_budget_exhausted(
                        run_id,
                        dimension="wall_time_seconds",
                        limit=budget.max_wall_time_seconds or 1.0,
                        observed=self._wall_time_observed(budget),
                    ):
                        yield event
                    return
                repeat_counts = (
                    (call, self._consecutive_tool_call_count(run_events, call))
                    for call in unresolved
                )
                repeated = next(
                    (
                        (call, repeats)
                        for call, repeats in repeat_counts
                        if repeats >= budget.max_repeated_tool_calls
                    ),
                    None,
                )
                if repetition_policy == "legacy" and not tool_active and repeated is not None:
                    async for event in self._emit_budget_exhausted(
                        run_id,
                        dimension="repeated_tool_calls",
                        limit=budget.max_repeated_tool_calls,
                        observed=repeated[1],
                    ):
                        yield event
                    return
                paused = False
                calls = (
                    unresolved
                    if (
                        not tool_active
                        and len(unresolved) > 1
                        and self._parallel_execution_safe(unresolved)
                    )
                    else [unresolved[0]]
                )
                async with aclosing(self._handle_calls(run_id, calls)) as delegated_events:
                    async for event, event_paused in delegated_events:
                        yield event
                        paused = paused or event_paused
                if paused:
                    return
                continue

            if state.execution_phase == "summary_only" and not state.pending_model_call_id:
                last_response = next(
                    (e for e in reversed(run_events) if e.type == EventType.MODEL_COMPLETED), None
                )
                summary_sequence = max(
                    e.sequence for e in run_events if e.type == EventType.RUN_SUMMARY_REQUESTED
                )
                if (
                    last_response
                    and last_response.sequence > summary_sequence
                    and not last_response.payload.get("tool_calls")
                    and last_response.payload.get("stop_reason") != "output_limit"
                    and str(last_response.payload.get("final_text") or "").strip()
                    and not _is_serialized_tool_invocation(str(last_response.payload["final_text"]))
                    and not any(
                        e.type == EventType.STEERING_APPLIED and e.sequence > last_response.sequence
                        for e in run_events
                    )
                ):
                    # A crash after model.completed must not lose a valid summary,
                    # or consume another provider call simply to persist completion.
                    if (
                        (
                            budget.max_total_tokens is not None
                            and state.usage.total_tokens > budget.max_total_tokens
                        )
                        or (
                            budget.max_output_tokens_per_call is not None
                            and last_response.payload.get("usage", {}).get("output_tokens", 0)
                            > budget.max_output_tokens_per_call
                        )
                        or (
                            budget.max_cost_usd is not None
                            and state.estimated_cost_usd > budget.max_cost_usd
                        )
                    ):
                        yield await self._record(
                            run_id,
                            EventType.RUN_FAILED,
                            {
                                "error": "Recovered summary exceeded the persisted budget.",
                            },
                        )
                        return
                    output = join_continuation(
                        state.output_continuation_text,
                        str(last_response.payload["final_text"]),
                    )
                    if state.output != output:
                        yield await self._record(
                            run_id,
                            EventType.MESSAGE_COMPLETED,
                            {"role": "assistant", "content": output},
                        )
                    completed = await self._complete_if_no_pending_steering(
                        run_id,
                        output,
                        state=state,
                        run_events=run_events,
                    )
                    if completed is not None:
                        yield completed
                        return
                    continue
            if state.execution_phase == "summary_only" and state.summary_attempts >= 2:
                yield await self._record(
                    run_id,
                    EventType.RUN_FAILED,
                    {
                        "error": "Summary did not produce an answer within two model attempts.",
                    },
                )
                return
            if observation_enabled and state.execution_phase != "summary_only":
                hint = repetition.next_hint(budget)
                if hint is not None:
                    hint_event = await self._record_boundary(
                        state,
                        EventType.RUNTIME_REPETITION_HINT,
                        hint,
                    )
                    if hint_event is not None:
                        yield hint_event
                    continue

            if deadline_expired:
                async for event in self._emit_budget_exhausted(
                    run_id,
                    dimension="wall_time_seconds",
                    limit=budget.max_wall_time_seconds or 1.0,
                    observed=self._wall_time_observed(budget),
                ):
                    yield event
                return

            if budget.reasoning_effort is not None and not (
                state.model_capabilities and state.model_capabilities.reasoning_effort
            ):
                # 能力检查先于 ContextBuilder 和 Provider 调用, 保证不支持的请求及正文不会
                # 被意外发送给厂商。这对应验收中的 reasoning_guarded_before_provider。
                async for event in self._emit_budget_exhausted(
                    run_id,
                    dimension="reasoning_capability",
                    limit=1,
                    observed=0,
                ):
                    yield event
                return
            if budget.require_prompt_caching and not (
                state.model_capabilities and state.model_capabilities.prompt_caching
            ):
                async for event in self._emit_budget_exhausted(
                    run_id,
                    dimension="prompt_cache_capability",
                    limit=1,
                    observed=0,
                ):
                    yield event
                return

            # turn 表示模型调用次数, 不等于工具调用次数. 预算来自 run.started 快照,
            # 恢复后不会被新的进程配置静默改变.
            # An overflow retry repeats the same logical turn; it must not consume the
            # user's turn allowance a second time, though the extra model call is audited.
            effective_turns = (
                state.turns - context_retry_count - transient_retry_count - state.output_limit_calls
            )
            if effective_turns >= budget.max_turns:
                for event in await self._budget_exhausted(
                    run_id,
                    dimension="turns",
                    limit=budget.max_turns,
                    observed=effective_turns,
                ):
                    yield event
                return

            runtime_hint_ids: list[str] = []
            runtime_items: list[ModelInputItem] = []
            latest_hint = repetition.latest_hint
            if state.execution_phase == "summary_only":
                runtime_items = [
                    ModelInputItem(
                        kind="message",
                        role="system",
                        content=f"{SUMMARY_INSTRUCTION}\nRun: {state.run_id}.",
                        runtime_source="summary_only",
                    )
                ]
            elif (
                observation_enabled
                and latest_hint is not None
                and any(
                    str(latest_hint.id) in streak.hints for streak in repetition.streaks.values()
                )
            ):
                runtime_hint_ids = [str(latest_hint.id)]
                runtime_items = [
                    ModelInputItem(
                        kind="message",
                        role="system",
                        content=hint_item_text(latest_hint)
                        + (
                            " Registered tasks can be observed with terminal_wait."
                            if any(spec.name == "terminal_wait" for spec in self._registry.specs())
                            else ""
                        ),
                        runtime_source="repetition_hint",
                    )
                ]
            if v2_history is not None:
                ready: _PreparedContext | None = None
                async for step in self._prepare_v2_context(
                    state,
                    budget,
                    cast(_V2History, v2_history),
                    run_events,
                    runtime_items,
                    context_retry_limit,
                ):
                    if isinstance(step, AgentEvent):
                        yield step
                    else:
                        ready = step
                if ready is None:
                    if self._preparation_interrupted(state):
                        continue
                    return
                request = ready.request
                threshold = ready.threshold
                selected_prior_messages = ready.prior
            else:
                # 旧策略只供已有直接构造 Runtime 的兼容调用; 组合根使用 v2。
                compaction_event = await self._maybe_compact(run_id, state)
                if compaction_event is not None:
                    yield compaction_event
                    await self._refresh_projection(run_id, state, run_events)
                selected_prior_messages = list(prior_messages)
                context_state = state.model_copy(
                    update={"items": [*selected_prior_messages, *state.items]}
                )
                request = self._context_builder.build(context_state, self._specs_for_state(state))
                request = self._with_runtime_items(request, runtime_items, state)
                threshold = self._options.compaction_threshold_tokens
                while (
                    selected_prior_messages
                    and threshold is not None
                    and self._token_estimator.estimate_request(request) >= threshold
                ):
                    selected_prior_messages = _drop_oldest_prior_history_prefix(
                        selected_prior_messages  # pyright: ignore[reportUnknownArgumentType]
                    )
                    context_state = state.model_copy(
                        update={"items": [*selected_prior_messages, *state.items]}
                    )
                    request = self._context_builder.build(
                        context_state, self._specs_for_state(state)
                    )
                    request = self._with_runtime_items(request, runtime_items, state)

            # Once repetition is observed, reserve two bounded model requests in
            # all configured dimensions. Never call the provider past a hard budget.
            if observation_enabled and latest_hint and state.execution_phase != "summary_only":
                reserve_input = self._token_estimator.estimate_request(request) + 1024
                reserve_output = self._effective_output_cap(request, budget) or 1024
                remaining_wall_for_summary = self._remaining_wall_time(budget)
                token_reserve = 3 * (reserve_input + reserve_output)
                reserve_cost = self._usage_cost(
                    budget.pricing,
                    TokenUsage(
                        input_tokens=3 * reserve_input,
                        output_tokens=3 * reserve_output,
                    ),
                )
                if (
                    budget.max_turns - effective_turns <= 2
                    or (
                        remaining_wall_for_summary is not None
                        and remaining_wall_for_summary
                        <= 2 * self._options.model_call_timeout_seconds
                    )
                    or (
                        budget.max_total_tokens is not None
                        and budget.max_total_tokens - state.usage.total_tokens <= token_reserve
                    )
                    or (
                        budget.max_cost_usd is not None
                        and budget.max_cost_usd - state.estimated_cost_usd <= reserve_cost
                    )
                ):
                    summary_event = await self._record_boundary(
                        state,
                        EventType.RUN_SUMMARY_REQUESTED,
                        {
                            "reason": "repetition_budget_reserve",
                            "policy_version": POLICY,
                            "generated_hint_ids": runtime_hint_ids,
                            "delivered_hint_ids": sorted(
                                {
                                    hint
                                    for streak in repetition.streaks.values()
                                    for hint in streak.delivered
                                }
                            ),
                            "call_ids": [],
                        },
                    )
                    if summary_event is not None:
                        yield summary_event
                    continue
            # Reserve a final synthesis call when either turns or wall time run low.
            # A late tool call may complete, but leave no time to use its result.
            # Omit tool schemas at this boundary. Some providers ignore
            # tool_choice=none when tools remain present and return function
            # calls anyway; there is no following turn in which to use them.
            # Serialized tool-call text is still rejected below.
            remaining_wall = self._remaining_wall_time(budget)
            final_turn = (
                budget.terminal_synthesis_enabled
                and budget.max_turns >= 4
                and effective_turns == budget.max_turns - 1
            )
            terminal_reserve = (
                min(
                    self._options.model_call_timeout_seconds,
                    budget.max_wall_time_seconds / 2,
                )
                if (
                    budget.terminal_synthesis_enabled
                    and budget.max_wall_time_seconds is not None
                    and budget.max_wall_time_seconds >= 120
                )
                else None
            )
            final_window = (
                remaining_wall is not None
                and terminal_reserve is not None
                and remaining_wall <= terminal_reserve
            )
            structured_terminal = (
                state.execution_phase != "summary_only"
                and self._options.terminal_json_output
                and (final_turn or final_window or force_terminal)
            )
            if (final_turn or final_window or force_terminal) and (
                state.execution_phase != "summary_only"
            ):
                reason = (
                    "This is the last model turn allowed for this run."
                    if final_turn
                    else "The reserved final-answer window has begun."
                )
                request = request.model_copy(
                    update={
                        "instructions": (
                            f"{request.instructions}\n\n"
                            f"{reason} No tools are available in this final response. "
                            "A tool call now cannot be followed by another model turn. "
                            "Give the user the best answer supported by evidence already "
                            "gathered, in the requested format. If it cannot be answered "
                            "reliably, explain what is missing instead of guessing."
                        ),
                        "tool_choice": "none",
                        "tools": [],
                        # Evidence gathering is complete. Keep terminal synthesis
                        # bounded so a reasoning model does not spend the reserved
                        # answer window re-deriving the entire task.
                        "reasoning_effort": "minimal",
                    }
                )
                if structured_terminal:
                    request = request.model_copy(
                        update={
                            "instructions": (
                                f"{request.instructions}\n\nReturn exactly one JSON object "
                                "with a string field final_answer. Do not emit tool calls "
                                "or markup."
                            ),
                            "items": [
                                *request.items,
                                ModelInputItem.message(
                                    "user",
                                    "Stop researching. Answer my original question from the "
                                    "evidence already available. Return a JSON object with "
                                    "exactly the string field final_answer. Preserve the "
                                    "user-facing output format requested earlier, including "
                                    "any required literal answer prefix. If the evidence is "
                                    "insufficient, say so rather than inventing a fact.",
                                ),
                            ],
                            "output_format": "json_object",
                        }
                    )
                    request = self._with_terminal_task_reminder(request, state, budget)
            if budget.reasoning_effort is not None:
                request = request.model_copy(update={"reasoning_effort": budget.reasoning_effort})
            if (
                state.output_continuation_pending
                and state.output_limit_no_progress
                and state.model_capabilities
                and state.model_capabilities.reasoning_effort
            ):
                # Repeating an exhausted thinking budget cannot advance the answer.
                request = request.model_copy(update={"reasoning_effort": "none"})
            output_cap = self._effective_output_cap(request, budget)
            if state.task_planning_policy is not None:
                # Also guard legacy/custom builders: a plan cannot be silently discarded to fit.
                capacity = self._v2_context_budget(request, budget, output_cap or 4096)
                if not self._v2_request_fits(request, capacity.input_budget):
                    async for event in self._emit_budget_exhausted(
                        run_id,
                        dimension="context_window",
                        limit=max(1, capacity.input_budget),
                        observed=self._token_estimator.estimate_request(request),
                    ):
                        yield event
                    return
            if budget.max_total_tokens is not None:
                estimated_input = self._token_estimator.estimate_request(request)
                remaining = budget.max_total_tokens - state.usage.total_tokens
                available_output = remaining - estimated_input
                if available_output < 1:
                    for event in await self._budget_exhausted(
                        run_id,
                        dimension="total_tokens",
                        limit=budget.max_total_tokens,
                        observed=state.usage.total_tokens,
                        estimated_next_input=estimated_input,
                    ):
                        yield event
                    return
                output_cap = min(output_cap or available_output, available_output)
            estimated_input = self._token_estimator.estimate_request(request)
            difficulty_input = self._task_signal_tokens(request)
            request = request.model_copy(
                update={
                    "estimated_input_tokens": estimated_input,
                    "remaining_cost_usd": (
                        budget.max_cost_usd - state.estimated_cost_usd
                        if budget.max_cost_usd is not None
                        else None
                    ),
                    "task_difficulty": budget.task_difficulty
                    or self._task_difficulty(difficulty_input, budget.reasoning_effort),
                    "require_prompt_caching": budget.require_prompt_caching,
                }
            )
            affordable_output = self._affordable_output_tokens(
                budget, state, estimated_input=estimated_input
            )
            if affordable_output is not None:
                if affordable_output < 1:
                    async for event in self._emit_budget_exhausted(
                        run_id,
                        dimension="cost_usd",
                        limit=float(budget.max_cost_usd or 0),
                        observed=float(state.estimated_cost_usd),
                        estimated_next_input=estimated_input,
                    ):
                        yield event
                    return
                output_cap = min(output_cap or affordable_output, affordable_output)
            if output_cap is not None:
                request = request.model_copy(update={"max_output_tokens": output_cap})

            # 先记录 context.window_selected、turn.started 和 model.started, 再真正请求模型。
            # 即使请求超时或进程退出, 事件也能准确指出中断发生在第几轮、哪次模型调用。
            turn_id = uuid4()
            window_payload: dict[str, Any] = {
                "turn": state.turns + 1,
                "turn_id": str(turn_id),
                "strategy": (
                    "budgeted_context_v2"
                    if v2_history is not None
                    else "segmented_summary_recent_raw_v1"
                ),
                "prior_items_available": len(prior_messages),
                "prior_items_selected": len(selected_prior_messages),
                "summary_segments_selected": sum(
                    item.context_origin == "compacted_summary" for item in selected_prior_messages
                ),
                "raw_messages_selected": sum(
                    item.context_origin == "original" for item in selected_prior_messages
                ),
                "dropped_items": len(prior_messages) - len(selected_prior_messages),
                "estimated_input_tokens": estimated_input,
                "threshold_tokens": threshold,
                "image_inputs_selected": sum(len(image_references(item)) for item in request.items),
                "estimated_request_bytes": estimated_request_bytes(request),
                "through_event_sequence": state.last_sequence,
            }
            with self._observability.start_span(
                CONTEXT_WINDOW_SPAN,
                {
                    RUN_ID: str(run_id),
                    TURN_ID: str(turn_id),
                    CONTEXT_PRIOR_AVAILABLE: len(prior_messages),
                    CONTEXT_PRIOR_SELECTED: len(selected_prior_messages),
                    CONTEXT_DROPPED_ITEMS: (len(prior_messages) - len(selected_prior_messages)),
                    CONTEXT_TOKENS_AFTER: estimated_input,
                },
            ):
                yield await self._record(
                    run_id,
                    EventType.CONTEXT_WINDOW_SELECTED,
                    window_payload,
                )
            await self._refresh_projection(run_id, state, run_events)
            yield await self._record(
                run_id,
                EventType.TURN_STARTED,
                {"turn": state.turns + 1, "turn_id": str(turn_id)},
            )
            await self._refresh_projection(run_id, state, run_events)
            model_call_id = uuid4()
            yield await self._record(
                run_id,
                EventType.MODEL_STARTED,
                {
                    "turn": state.turns,
                    "turn_id": str(turn_id),
                    "provider": self._provider.name,
                    "model": request.model,
                    "max_output_tokens": request.max_output_tokens,
                    "output_continuation": state.output_continuation_pending,
                    "reasoning_effort": request.reasoning_effort,
                    "item_count": len(request.items),
                    "conversation_history": {
                        "strategy": (
                            "budgeted_context_v2"
                            if v2_history is not None
                            else "segmented_summary_recent_raw_v1"
                        ),
                        "message_count": len(selected_prior_messages),
                        "max_messages": self._options.conversation_history_max_messages,
                    },
                    "request": self._model_request_snapshot(request),
                },
                model_call_id=model_call_id,
                sensitivity=SensitivityLevel.SENSITIVE,
            )

            with (
                self._observability.start_span(
                    TURN_SPAN,
                    {RUN_ID: str(run_id), TURN_ID: str(turn_id)},
                ),
                self._observability.start_span(
                    MODEL_SPAN,
                    {
                        RUN_ID: str(run_id),
                        TURN_ID: str(turn_id),
                        MODEL_CALL_ID: str(model_call_id),
                        PROVIDER_NAME: self._provider.name,
                        MODEL_NAME: request.model,
                        **(
                            {REASONING_EFFORT: request.reasoning_effort}
                            if request.reasoning_effort is not None
                            else {}
                        ),
                    },
                ) as model_span,
            ):
                model_span.set_io("input", request)
                model_emitted_content = False
                model_emitted_text = False
                pending_delta = ""
                pending_kind: Literal["reasoning", "text"] | None = None
                last_delta_flush = monotonic()

                async def flush_delta(delta_turn_id: UUID = turn_id) -> AgentEvent | None:
                    nonlocal pending_delta, pending_kind, last_delta_flush
                    if not pending_delta:
                        return None
                    payload: dict[str, str] = {
                        "delta": pending_delta,
                        "turn_id": str(delta_turn_id),
                    }
                    if pending_kind == "reasoning":
                        payload["kind"] = "reasoning"
                    pending_delta = ""
                    pending_kind = None
                    last_delta_flush = monotonic()
                    return await self._record(run_id, EventType.MESSAGE_DELTA, payload)

                try:
                    response = None
                    fallback_count = 0
                    active_pricing = budget.pricing
                    active_route_key = request.model
                    first_stream_delta = True
                    model_stream = self._stream_model(request)
                    call_wall_limit = self._remaining_wall_time(budget)
                    if (
                        call_wall_limit is not None
                        and terminal_reserve is not None
                        and not (final_turn or final_window or force_terminal)
                    ):
                        call_wall_limit = max(0.001, call_wall_limit - terminal_reserve)
                    async with asyncio.timeout(call_wall_limit):
                        async with aclosing(model_stream) as stream:
                            while True:
                                with api_capture_scope(
                                    store=self._api_capture,
                                    run_id=str(run_id),
                                    conversation_id=str(state.conversation_id or run_id),
                                    model_call_id=str(model_call_id),
                                    turn_id=str(turn_id),
                                    purpose="model",
                                ):
                                    cancelled, stream_event = await self._next_model_stream_event(
                                        run_id, stream
                                    )
                                if cancelled:
                                    return
                                if stream_event is None:
                                    if event := await flush_delta():
                                        yield event
                                    break
                                if stream_event.type in {"route_selected", "route_fallback"}:
                                    if event := await flush_delta():
                                        yield event
                                    # 路由器通过流事件公开选路证据。Runtime 将其持久化, 而不是只
                                    # 放在日志中, 后续才能复现实际供应商、价格版本和降级次数。
                                    signal = stream_event.route_signal
                                    if signal is None:
                                        raise ValueError("Routing stream event omitted evidence.")
                                    route = signal.route
                                    active_route_key = route.route_id
                                    active_pricing = route.pricing
                                    if stream_event.type == "route_fallback":
                                        fallback_count += 1
                                    model_span.set_attribute(MODEL_ROUTE_ID, route.route_id)
                                    model_span.set_attribute(MODEL_ROUTE_PROVIDER, route.provider)
                                    model_span.set_attribute(
                                        MODEL_ROUTE_CATALOG_VERSION, route.catalog_version
                                    )
                                    model_span.set_attribute(MODEL_FALLBACK_COUNT, fallback_count)
                                    yield await self._record(
                                        run_id,
                                        (
                                            EventType.MODEL_FALLBACK
                                            if stream_event.type == "route_fallback"
                                            else EventType.MODEL_ROUTE_SELECTED
                                        ),
                                        {
                                            "route_id": route.route_id,
                                            "catalog_version": route.catalog_version,
                                            "provider": route.provider,
                                            "model": route.model,
                                            "capabilities": route.capabilities.model_dump(
                                                mode="json"
                                            ),
                                            "pricing_version": (
                                                route.pricing.version if route.pricing else None
                                            ),
                                            "estimated_cost_usd": (
                                                str(signal.estimated_cost_usd)
                                                if signal.estimated_cost_usd is not None
                                                else None
                                            ),
                                            "fallback_from_route_id": (
                                                signal.fallback_from_route_id
                                            ),
                                            "failure_category": signal.failure_category,
                                            "task_difficulty": request.task_difficulty,
                                        },
                                        model_call_id=model_call_id,
                                    )
                                elif stream_event.type in {"reasoning_delta", "text_delta"}:
                                    delta = stream_event.delta or ""
                                    if delta:
                                        model_emitted_content = True
                                        if stream_event.type == "text_delta":
                                            model_emitted_text = True
                                        kind: Literal["reasoning", "text"] = (
                                            "reasoning"
                                            if stream_event.type == "reasoning_delta"
                                            else "text"
                                        )
                                        if pending_kind is not None and pending_kind != kind:
                                            if event := await flush_delta():
                                                yield event
                                        pending_kind = kind
                                        pending_delta += delta
                                        # Show the first fragment immediately. Later fragments
                                        # are persisted in bounded batches to avoid thousands of
                                        # SQLite writes on token-by-token reasoning streams.
                                        if (
                                            first_stream_delta
                                            or len(pending_delta) >= 256
                                            or monotonic() - last_delta_flush >= 0.2
                                        ):
                                            if event := await flush_delta():
                                                yield event
                                        first_stream_delta = False
                                else:
                                    if event := await flush_delta():
                                        yield event
                                    response = stream_event.response
                except _RunCancelled:
                    return
                except TimeoutError:
                    if event := await flush_delta():
                        yield event
                    reserve_available = (
                        not (final_turn or final_window or force_terminal)
                        and terminal_reserve is not None
                        and (self._remaining_wall_time(budget) or 0) > 0
                    )
                    model_span.set_error(
                        "TerminalReserveReached" if reserve_available else "WallTimeBudgetExceeded"
                    )
                    model_span.set_io("output", {"error": "timeout"})
                    yield await self._record(
                        run_id,
                        EventType.MODEL_FAILED,
                        {
                            "error": (
                                "Model generation reached the reserved final-answer window."
                                if reserve_available
                                else "Model generation exceeded the persisted wall-time deadline."
                            ),
                            "category": (
                                "terminal_reserve" if reserve_available else "budget_exhausted"
                            ),
                            "retryable": False,
                        },
                        model_call_id=model_call_id,
                    )
                    if reserve_available:
                        force_terminal = True
                        yield await self._record(
                            run_id,
                            EventType.TURN_COMPLETED,
                            {"turn": state.turns, "outcome": "terminal_reserve"},
                        )
                        continue
                    async for event in self._emit_budget_exhausted(
                        run_id,
                        dimension="wall_time_seconds",
                        limit=budget.max_wall_time_seconds or 1.0,
                        observed=self._wall_time_observed(budget),
                    ):
                        yield event
                    return
                except Exception as error:
                    if event := await flush_delta():
                        yield event
                    model_span.set_error(type(error).__name__)
                    # Provider 异常被规范化成领域事件, 避免 SDK 异常类型泄漏到 API 层.
                    message = f"{type(error).__name__}: {error}"
                    payload: dict[str, Any] = {"error": message}
                    if isinstance(error, ModelProviderError):
                        payload.update(
                            {
                                "category": error.kind.value,
                                "retryable": error.retryable,
                                **(
                                    {"stream_recovery_exhausted": True}
                                    if error.stream_recovery_exhausted
                                    else {}
                                ),
                                "attempts": error.attempts,
                                "attempt_diagnostics": error.attempt_diagnostics,
                            }
                        )
                    model_span.set_io("output", payload)
                    yield await self._record(
                        run_id,
                        EventType.MODEL_FAILED,
                        payload,
                        model_call_id=model_call_id,
                    )
                    retry_wall_time = self._remaining_wall_time(budget)
                    if (
                        v2_history is not None
                        and isinstance(error, ModelProviderError)
                        and error.kind == ProviderErrorKind.CONTEXT_WINDOW
                        and not model_emitted_content
                        and context_retry_count == 0
                    ):
                        context_retry_count = 1
                        context_retry_limit = int(
                            max(1, estimated_input - max(256, estimated_input // 10))
                        )
                        yield await self._record(
                            run_id,
                            EventType.TURN_COMPLETED,
                            {"turn": state.turns, "outcome": "context_retry"},
                        )
                        continue
                    if (
                        isinstance(error, ModelProviderError)
                        and error.kind in (ProviderErrorKind.TRANSIENT, ProviderErrorKind.TIMEOUT)
                        and error.retryable
                        and not error.stream_recovery_exhausted
                        and not model_emitted_text
                        and transient_retry_count == 0
                        and (retry_wall_time is None or retry_wall_time > 0)
                        and not (
                            error.kind == ProviderErrorKind.TIMEOUT
                            and budget.terminal_synthesis_enabled
                        )
                    ):
                        # The failed attempt only streamed reasoning, which is
                        # audit data and never enters the next model request.
                        # Retrying after user-visible text would duplicate output.
                        transient_retry_count = 1
                        yield await self._record(
                            run_id,
                            EventType.TURN_COMPLETED,
                            {"turn": state.turns, "outcome": "transient_retry"},
                        )
                        continue
                    if (
                        isinstance(error, ModelProviderError)
                        and error.kind == ProviderErrorKind.TIMEOUT
                        and budget.terminal_synthesis_enabled
                        and not (final_turn or final_window or force_terminal)
                        and (self._remaining_wall_time(budget) or 0) > 0
                    ):
                        force_terminal = True
                        yield await self._record(
                            run_id,
                            EventType.TURN_COMPLETED,
                            {"turn": state.turns, "outcome": "terminal_reserve"},
                        )
                        continue
                    yield await self._record(run_id, EventType.RUN_FAILED, {"error": message})
                    return
                if response is None:
                    message = "Model stream ended without a completed response."
                    model_span.set_error("IncompleteModelStreamError")
                    model_span.set_io("output", {"error": message})
                    yield await self._record(
                        run_id,
                        EventType.MODEL_FAILED,
                        {"error": message, "category": "incomplete_stream", "retryable": True},
                        model_call_id=model_call_id,
                    )
                    yield await self._record(run_id, EventType.RUN_FAILED, {"error": message})
                    return
                model_span.set_io("output", response)
                model_span.set_attribute(INPUT_TOKENS, response.usage.input_tokens)
                model_span.set_attribute(OUTPUT_TOKENS, response.usage.output_tokens)
                self._token_calibrator.observe(
                    active_route_key,
                    estimated=estimated_input,
                    actual=response.usage.input_tokens,
                )
                response_cost = self._usage_cost(active_pricing, response.usage)
                if active_pricing is not None:
                    model_span.set_attribute(ESTIMATED_COST_USD, float(response_cost))

            # A provider can return typed tool calls even after receiving no tool
            # schemas and tool_choice=none. Preserve them for audit, but never add
            # these forbidden calls to the conversation as pending work.
            output_limited = response.stop_reason == "output_limit"
            recovery_prompt = continuation_prompt(state, response) if output_limited else None
            if output_limited:
                response = response.model_copy(update={"tool_calls": []})
            elif response.tool_calls and state.output_continuation_text:
                response = response.model_copy(
                    update={
                        "final_text": join_continuation(
                            state.output_continuation_text,
                            response.final_text or "",
                        )
                    }
                )
            terminal_tool_violation = request.tool_choice == "none" and bool(response.tool_calls)
            # A completed upstream response can still contain no user answer.
            # Reuse the single no-tools terminal recovery, but never replay after
            # user-visible streamed text or turn an empty research turn into a loop.
            terminal_empty_response = (
                request.tool_choice == "none"
                and not response.tool_calls
                and not (response.final_text or "").strip()
                and not model_emitted_text
            )
            rejected_terminal_calls = (
                [call.model_dump(mode="json") for call in response.tool_calls]
                if terminal_tool_violation
                else []
            )
            # 保存归一化响应和 usage, 不保存不可序列化的厂商 SDK 对象。Reducer 会累计用量
            # 和成本, 并把 allowed tool_calls 加入当前 Run 的 ModelInputItem 列表。
            yield await self._record(
                run_id,
                EventType.MODEL_COMPLETED,
                {
                    "response_id": response.response_id,
                    "runtime_hint_ids": runtime_hint_ids,
                    "stop_reason": response.stop_reason,
                    **(
                        {
                            "continuation_prompt": recovery_prompt,
                            "warning": state.output_limit_calls == 0,
                        }
                        if output_limited
                        else {}
                    ),
                    "final_text": response.final_text,
                    "reasoning": response.reasoning,
                    "reasoning_id": response.reasoning_id,
                    "tool_calls": []
                    if (terminal_tool_violation and state.execution_phase != "summary_only")
                    else [call.model_dump(mode="json") for call in response.tool_calls],
                    "usage": response.usage.model_dump(mode="json"),
                    "estimated_cost_usd": str(response_cost),
                    "provider_metadata": {
                        **response.provider_metadata,
                        **(
                            {"rejected_terminal_tool_calls": rejected_terminal_calls}
                            if terminal_tool_violation
                            else {}
                        ),
                    },
                },
                model_call_id=model_call_id,
            )
            await self._refresh_projection(run_id, state, run_events)
            updated = state
            if (
                budget.max_output_tokens_per_call is not None
                and response.usage.output_tokens > budget.max_output_tokens_per_call
            ):
                for event in await self._budget_exhausted(
                    run_id,
                    dimension="output_tokens_per_call",
                    limit=budget.max_output_tokens_per_call,
                    observed=response.usage.output_tokens,
                ):
                    yield event
                return
            if (
                budget.max_total_tokens is not None
                and updated.usage.total_tokens > budget.max_total_tokens
            ):
                for event in await self._budget_exhausted(
                    run_id,
                    dimension="total_tokens",
                    limit=budget.max_total_tokens,
                    observed=updated.usage.total_tokens,
                ):
                    yield event
                return
            if budget.max_cost_usd is not None and updated.estimated_cost_usd > budget.max_cost_usd:
                async for event in self._emit_budget_exhausted(
                    run_id,
                    dimension="cost_usd",
                    limit=float(budget.max_cost_usd),
                    observed=float(updated.estimated_cost_usd),
                ):
                    yield event
                return

            if output_limited:
                # A length stop is a completed API call, not a completed task or a
                # failed run. Its response, usage and recovery nudge are one fact,
                # so a restart can continue even before turn.completed is written.
                yield await self._record(
                    run_id,
                    EventType.TURN_COMPLETED,
                    {"turn": state.turns, "outcome": "output_continuation"},
                )
                continue

            if state.execution_phase == "summary_only" and (
                response.tool_calls
                or not (response.final_text or "").strip()
                or _is_serialized_tool_invocation(response.final_text or "")
            ):
                # Calls are durable and paired by the summary dispatcher on the
                # next iteration. The attempt count is durable across crashes.
                continue

            if response.tool_calls and not terminal_tool_violation:
                # 工具不会在这个分支立即执行. 下一次 while 先从事件中找 unresolved call,
                # 再统一经过注册表、权限策略和执行器.
                yield await self._record(
                    run_id,
                    EventType.TURN_COMPLETED,
                    {"turn": state.turns, "outcome": "tool_calls"},
                )
                continue

            if (
                (response.final_text or "").strip()
                or terminal_tool_violation
                or terminal_empty_response
            ):
                # Some tool-capable providers can serialize a wished-for tool
                # invocation into output_text even when tool_choice=none. It is
                # not a user answer and must never become run.completed.
                final_text = join_continuation(
                    state.output_continuation_text,
                    response.final_text or "",
                )
                if (
                    structured_terminal
                    and not terminal_tool_violation
                    and not terminal_empty_response
                    and not _is_serialized_tool_invocation(final_text)
                ):
                    parsed_terminal = _terminal_json_answer(
                        response.model_copy(update={"final_text": final_text})
                    )
                    if parsed_terminal is not None:
                        final_text = parsed_terminal
                    elif final_text.lstrip().startswith("{"):
                        yield await self._record(
                            run_id,
                            EventType.RUN_FAILED,
                            {"error": "Terminal JSON response omitted a valid final_answer."},
                        )
                        return
                if (
                    terminal_tool_violation
                    or terminal_empty_response
                    or _is_serialized_tool_invocation(final_text)
                ):
                    violation_description = (
                        "Model returned an empty terminal response"
                        if terminal_empty_response
                        else "Model returned typed tool calls despite tool_choice=none"
                        if terminal_tool_violation
                        else "Model emitted tool-call markup"
                    )
                    if request.tool_choice != "none":
                        yield await self._record(
                            run_id,
                            EventType.RUN_FAILED,
                            {"error": f"{violation_description} instead of an answer."},
                        )
                        return
                    recovery_request = request.model_copy(
                        update={
                            "instructions": (
                                f"{request.instructions}\n\nReturn exactly one JSON object "
                                "with a string field final_answer containing the complete "
                                "user-facing answer. Do not emit tool calls or markup."
                            ),
                            "items": [
                                *request.items,
                                ModelInputItem.message(
                                    "user",
                                    "Stop researching. Do not call tools. Based only on "
                                    "evidence already in this conversation, answer my original "
                                    "question now. Return one JSON object with exactly the "
                                    "string field final_answer. That string must preserve the "
                                    "exact user-facing output format requested earlier, "
                                    "including any required literal answer prefix. If evidence "
                                    "is insufficient, say so in that field rather than "
                                    "inventing a fact.",
                                ),
                            ],
                            "tools": [],
                            "tool_choice": "none",
                            "output_format": "json_object",
                        }
                    )
                    recovery_request = self._with_terminal_task_reminder(
                        recovery_request, state, budget
                    )
                    recovery_input = self._token_estimator.estimate_request(recovery_request)
                    recovery_output_cap = recovery_request.max_output_tokens
                    if budget.max_total_tokens is not None:
                        available = (
                            budget.max_total_tokens - state.usage.total_tokens - recovery_input
                        )
                        if available < 1:
                            async for event in self._emit_budget_exhausted(
                                run_id,
                                dimension="total_tokens",
                                limit=budget.max_total_tokens,
                                observed=state.usage.total_tokens,
                                estimated_next_input=recovery_input,
                            ):
                                yield event
                            return
                        recovery_output_cap = min(recovery_output_cap or available, available)
                    affordable = self._affordable_output_tokens(
                        budget, state, estimated_input=recovery_input
                    )
                    if affordable is not None:
                        if affordable < 1:
                            async for event in self._emit_budget_exhausted(
                                run_id,
                                dimension="cost_usd",
                                limit=float(budget.max_cost_usd or 0),
                                observed=float(state.estimated_cost_usd),
                                estimated_next_input=recovery_input,
                            ):
                                yield event
                            return
                        recovery_output_cap = min(recovery_output_cap or affordable, affordable)
                    recovery_request = recovery_request.model_copy(
                        update={
                            "estimated_input_tokens": recovery_input,
                            "max_output_tokens": recovery_output_cap,
                        }
                    )
                    recovery_call_id = uuid4()
                    yield await self._record(
                        run_id,
                        EventType.MODEL_STARTED,
                        {
                            "turn": state.turns,
                            "turn_id": str(turn_id),
                            "provider": self._provider.name,
                            "model": recovery_request.model,
                            "max_output_tokens": recovery_request.max_output_tokens,
                            "reasoning_effort": recovery_request.reasoning_effort,
                            "item_count": len(recovery_request.items),
                            "recovery": "terminal_json",
                            "recovery_trigger": (
                                "empty_terminal"
                                if terminal_empty_response
                                else "terminal_tool_violation"
                            ),
                            "request": self._model_request_snapshot(recovery_request),
                        },
                        model_call_id=recovery_call_id,
                        sensitivity=SensitivityLevel.SENSITIVE,
                    )
                    try:
                        async with asyncio.timeout(self._remaining_wall_time(budget)):
                            with (
                                api_capture_scope(
                                    store=self._api_capture,
                                    run_id=str(run_id),
                                    conversation_id=str(state.conversation_id or run_id),
                                    model_call_id=str(recovery_call_id),
                                    purpose="model_recovery",
                                ),
                                self._observability.start_span(
                                    MODEL_SPAN,
                                    {
                                        RUN_ID: str(run_id),
                                        MODEL_CALL_ID: str(recovery_call_id),
                                        MODEL_NAME: recovery_request.model,
                                        OPERATION: "model_recovery",
                                    },
                                ) as recovery_span,
                            ):
                                recovery_span.set_io("input", recovery_request)
                                recovered = await self._provider.generate(recovery_request)
                                recovery_span.set_io("output", recovered)
                                usage = recovered.usage
                                recovery_span.set_attribute(INPUT_TOKENS, usage.input_tokens)
                                recovery_span.set_attribute(OUTPUT_TOKENS, usage.output_tokens)
                    except TimeoutError:
                        yield await self._record(
                            run_id,
                            EventType.MODEL_FAILED,
                            {
                                "error": "Terminal recovery exceeded the wall-time deadline.",
                                "category": "budget_exhausted",
                                "retryable": False,
                            },
                            model_call_id=recovery_call_id,
                        )
                        async for event in self._emit_budget_exhausted(
                            run_id,
                            dimension="wall_time_seconds",
                            limit=budget.max_wall_time_seconds or 1.0,
                            observed=self._wall_time_observed(budget),
                        ):
                            yield event
                        return
                    except Exception as error:
                        yield await self._record(
                            run_id,
                            EventType.MODEL_FAILED,
                            {
                                "error": f"Terminal JSON recovery failed: {type(error).__name__}",
                                "category": "terminal_recovery",
                                "retryable": False,
                            },
                            model_call_id=recovery_call_id,
                        )
                        yield await self._record(
                            run_id,
                            EventType.RUN_FAILED,
                            {"error": f"{violation_description}; terminal recovery failed."},
                        )
                        return
                    recovered_cost = self._usage_cost(active_pricing, recovered.usage)
                    recovered_limit = recovered.stop_reason == "output_limit"
                    yield await self._record(
                        run_id,
                        EventType.MODEL_COMPLETED,
                        {
                            "response_id": recovered.response_id,
                            "stop_reason": recovered.stop_reason,
                            **(
                                {
                                    "continuation_prompt": continuation_prompt(state, recovered),
                                    "warning": state.output_limit_calls == 0,
                                }
                                if recovered_limit
                                else {}
                            ),
                            "final_text": recovered.final_text,
                            "reasoning": recovered.reasoning,
                            "reasoning_id": recovered.reasoning_id,
                            "tool_calls": []
                            if recovered_limit
                            else [call.model_dump(mode="json") for call in recovered.tool_calls],
                            "usage": recovered.usage.model_dump(mode="json"),
                            "estimated_cost_usd": str(recovered_cost),
                            "provider_metadata": {
                                **recovered.provider_metadata,
                                "recovery": "terminal_json",
                            },
                        },
                        model_call_id=recovery_call_id,
                    )
                    await self._refresh_projection(run_id, state, run_events)
                    if (
                        budget.max_output_tokens_per_call is not None
                        and recovered.usage.output_tokens > budget.max_output_tokens_per_call
                    ):
                        async for event in self._emit_budget_exhausted(
                            run_id,
                            dimension="output_tokens_per_call",
                            limit=budget.max_output_tokens_per_call,
                            observed=recovered.usage.output_tokens,
                        ):
                            yield event
                        return
                    if (
                        budget.max_total_tokens is not None
                        and state.usage.total_tokens > budget.max_total_tokens
                    ):
                        async for event in self._emit_budget_exhausted(
                            run_id,
                            dimension="total_tokens",
                            limit=budget.max_total_tokens,
                            observed=state.usage.total_tokens,
                        ):
                            yield event
                        return
                    if (
                        budget.max_cost_usd is not None
                        and state.estimated_cost_usd > budget.max_cost_usd
                    ):
                        async for event in self._emit_budget_exhausted(
                            run_id,
                            dimension="cost_usd",
                            limit=float(budget.max_cost_usd),
                            observed=float(state.estimated_cost_usd),
                        ):
                            yield event
                        return
                    if recovered_limit:
                        force_terminal = True
                        continue
                    final_text = _terminal_json_answer(recovered)
                    if final_text is None:
                        yield await self._record(
                            run_id,
                            EventType.RUN_FAILED,
                            {
                                "error": f"{violation_description}; terminal recovery "
                                "did not return a valid final_answer."
                            },
                        )
                        return
                # 只有没有工具调用时 final_text 才结束 run, 防止漏掉待执行工具.
                yield await self._record(
                    run_id,
                    EventType.MESSAGE_COMPLETED,
                    {"role": "assistant", "content": final_text},
                )
                yield await self._record(
                    run_id,
                    EventType.TURN_COMPLETED,
                    {"turn": state.turns, "outcome": "final_answer"},
                )
                completed = await self._complete_if_no_pending_steering(
                    run_id,
                    final_text,
                    state=state,
                    run_events=run_events,
                )
                if completed is not None:
                    yield completed
                    return
                continue

            # 空响应不是有效停止条件. 明确失败比无声循环更容易诊断.
            error = "Model returned neither a final answer nor a tool call."
            yield await self._record(run_id, EventType.RUN_FAILED, {"error": error})
            return

    async def _budget_exhausted(
        self,
        run_id: UUID,
        *,
        dimension: str,
        limit: int | float,
        observed: int | float,
        estimated_next_input: int | None = None,
    ) -> list[AgentEvent]:
        """在安全点记录单一预算终态, 不复制 Prompt 或输出正文。"""

        payload: dict[str, Any] = {
            "dimension": dimension,
            "limit": limit,
            "observed": observed,
        }
        if estimated_next_input is not None:
            payload["estimated_next_input"] = estimated_next_input
        exhausted = await self._record(run_id, EventType.RUN_BUDGET_EXHAUSTED, payload)
        return [exhausted]

    async def _emit_budget_exhausted(
        self,
        run_id: UUID,
        *,
        dimension: str,
        limit: int | float,
        observed: int | float,
        estimated_next_input: int | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        for event in await self._budget_exhausted(
            run_id,
            dimension=dimension,
            limit=limit,
            observed=observed,
            estimated_next_input=estimated_next_input,
        ):
            yield event

    def _deadline_expired(self, budget: RunBudget) -> bool:
        return budget.deadline_at is not None and self._now() >= budget.deadline_at

    def _current_workspace_key(self) -> str:
        return workspace_binding_key(self._options.workspace)

    def _current_workspace_root(self) -> str:
        return str(self._options.workspace.resolve())

    def _continue_workspace_root(self, stored: str) -> str:
        return stored or self._current_workspace_root()

    def _continue_workspace_key(self, stored: str) -> str:
        """延续会话时核对工作区绑定。空标识来自旧事件, 按当前进程工作区补记。"""

        current = self._current_workspace_key()
        if stored and stored != current:
            raise ValueError("Conversation is bound to a different workspace.")
        return stored or current

    def _resolve_workspace(self, requested: Path | None) -> tuple[Path, str]:
        root = self._options.workspace.resolve()
        target = (requested or root).resolve()
        if not target.is_relative_to(root):
            raise ValueError("Run workspace must stay inside the configured workspace root.")
        target.mkdir(parents=True, exist_ok=True)
        relative = target.relative_to(root).as_posix()
        return target, relative or "."

    def _workspace_from_state(self, state: RunState) -> Path:
        return self._resolve_workspace(self._options.workspace / state.workspace_path)[0]

    async def _workspace_for_run(self, run_id: UUID) -> Path:
        events = await self._state_reader.load(run_id)
        if not events:
            raise KeyError(f"Run {run_id} was not found.")
        return self._workspace_from_state(reduce_run(events, run_id=run_id))

    @staticmethod
    def _task_difficulty(
        estimated_input: int,
        reasoning_effort: Literal["minimal", "low", "medium", "high"] | None,
    ) -> Literal["simple", "standard", "complex"]:
        if reasoning_effort in {"medium", "high"} or estimated_input > 2_000:
            return "complex"
        if estimated_input <= 256 and reasoning_effort is None:
            return "simple"
        return "standard"

    def _task_signal_tokens(self, request: ModelRequest) -> int:
        """Estimate task difficulty from the latest user request only.

        System instructions and tool schemas are fixed Agent capabilities, not
        evidence that the user's task is complex.  Counting them made route
        selection change whenever a tool was added, even for a one-line task.
        Explicit ``RunBudget.task_difficulty`` remains the authoritative override.
        """

        latest_user = next(
            (
                item
                for item in reversed(request.items)
                if item.kind == "message"
                and item.role == "user"
                and not item.output_continuation
                and item.runtime_source != "task_plan"
            ),
            None,
        )
        if latest_user is None:
            return 0
        return self._token_estimator.estimate_items([latest_user], include_media=False)

    def _remaining_wall_time(self, budget: RunBudget) -> float | None:
        if budget.deadline_at is None:
            return None
        return max(0.0, (budget.deadline_at - self._now()).total_seconds())

    def _wall_time_observed(self, budget: RunBudget) -> float:
        if budget.deadline_at is None or budget.max_wall_time_seconds is None:
            return 0.0
        started_at = budget.deadline_at - timedelta(seconds=budget.max_wall_time_seconds)
        return max(0.0, (self._now() - started_at).total_seconds())

    @staticmethod
    def _usage_cost(pricing: ModelPricing | None, usage: TokenUsage) -> Decimal:
        if pricing is None:
            return Decimal(0)
        million = Decimal(1_000_000)
        return (
            Decimal(usage.input_tokens) * pricing.input_usd_per_million_tokens
            + Decimal(usage.output_tokens) * pricing.output_usd_per_million_tokens
        ) / million

    @staticmethod
    def _affordable_output_tokens(
        budget: RunBudget,
        state: RunState,
        *,
        estimated_input: int,
    ) -> int | None:
        if budget.max_cost_usd is None or budget.pricing is None:
            return None
        million = Decimal(1_000_000)
        remaining = budget.max_cost_usd - state.estimated_cost_usd
        remaining -= (
            Decimal(estimated_input) * budget.pricing.input_usd_per_million_tokens / million
        )
        if remaining < 0:
            return 0
        output_rate = budget.pricing.output_usd_per_million_tokens
        if output_rate == 0:
            return None
        return int((remaining * million / output_rate).to_integral_value(rounding=ROUND_FLOOR))

    @staticmethod
    def _consecutive_tool_call_count(events: list[AgentEvent], call: ToolCall) -> int:
        target = (call.name, call.model_dump(mode="json")["arguments"])
        count = 0
        for event in reversed(events):
            if event.type != EventType.MODEL_COMPLETED:
                continue
            raw_calls = event.payload.get("tool_calls")
            if not isinstance(raw_calls, list):
                break
            raw_calls = cast(list[Any], raw_calls)
            if len(raw_calls) != 1:
                break
            candidate = ToolCall.model_validate(raw_calls[0])
            signature = (candidate.name, candidate.model_dump(mode="json")["arguments"])
            if signature != target:
                break
            count += 1
        return count

    async def _stream_model(self, request: ModelRequest) -> AsyncGenerator[ModelStreamEvent, None]:
        """使用可选流式端口; 老 Provider 安全降级为单个 delta 加 completed."""

        if isinstance(self._provider, StreamingModelProvider):
            provider_stream = self._provider.stream(request)
            async with aclosing(
                cast(AsyncGenerator[ModelStreamEvent, None], provider_stream)
            ) as stream:
                async for event in stream:
                    yield event
            return
        response = await self._provider.generate(request)
        for event in ModelStreamEvent.synthesized_from(response):
            yield event

    @staticmethod
    def _with_runtime_items(
        request: ModelRequest,
        items: list[ModelInputItem],
        state: RunState,
    ) -> ModelRequest:
        request = project_plan(request, state)
        return request.model_copy(
            update={
                "items": [*request.items, *items],
                **(
                    {"tools": [], "tool_choice": "none"}
                    if state.execution_phase == "summary_only"
                    else {}
                ),
            }
        )

    async def _record_boundary(
        self,
        state: RunState,
        event_type: EventType,
        payload: dict[str, Any],
    ) -> AgentEvent | None:
        """A stale observation must be recomputed, not appended after concurrent facts."""
        try:
            return await self._event_store.append(
                state.run_id,
                event_type,
                payload,
                expected_sequence=state.last_sequence,
                conversation_id=state.conversation_id,
            )
        except ConcurrencyError:
            return None

    async def _complete_if_no_pending_steering(
        self,
        run_id: UUID,
        output: str,
        *,
        state: RunState,
        run_events: list[AgentEvent],
    ) -> AgentEvent | None:
        """以乐观并发保证 Steering 请求与 run.completed 只有一个先发生。"""

        await self._refresh_projection(run_id, state, run_events)
        if state.pending_steering:
            return None
        try:
            return await self._event_store.append(
                run_id,
                EventType.RUN_COMPLETED,
                {
                    "output": output,
                    **(
                        {"plan_at_final": current_plan_view(state)}
                        if state.task_planning_policy
                        else {}
                    ),
                    **(
                        {
                            "completion": "handoff",
                            "handoff_reason": state.summary_reason,
                            "summary_evidence": state.summary_evidence,
                        }
                        if state.execution_phase == "summary_only"
                        else {}
                    ),
                },
                expected_sequence=state.last_sequence,
                conversation_id=state.conversation_id,
            )
        except ConcurrencyError:
            latest = await self._event_store.load_latest(run_id)
            if latest and latest.type == EventType.RUN_CANCELLED:
                raise _RunCancelled from None
            if latest and latest.type == EventType.STEERING_REQUESTED:
                return None
            raise

    async def _cancellation_requested(self, run_id: UUID) -> bool:
        signal = self._cancel_requests.get(run_id)
        if signal is not None and signal.is_set():
            return True
        latest = await self._event_store.load_latest(run_id)
        return latest is not None and latest.type == EventType.RUN_CANCELLED

    @staticmethod
    def _tool_execution_active(events: list[AgentEvent]) -> bool:
        """已开始的工具必须先写入结果, 避免取消把副作用变成不可恢复的悬空事实。"""

        started: set[str] = set()
        finished: set[str] = set()
        for event in events:
            raw_call = event.payload.get("call")
            if not isinstance(raw_call, dict):
                continue
            raw_call = cast(dict[str, Any], raw_call)
            call_id = raw_call.get("call_id")
            if not isinstance(call_id, str):
                continue
            if event.type == EventType.TOOL_STARTED:
                started.add(call_id)
            elif event.type in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED}:
                finished.add(call_id)
        return bool(started - finished)

    @staticmethod
    def _reject_control_after_tool_execution(events: list[AgentEvent], *, operation: str) -> None:
        if any(event.type == EventType.TOOL_STARTED for event in events):
            raise ValueError(
                f"Run cannot {operation} after a tool execution; use a compensating "
                "follow-up instead."
            )

    async def _next_model_stream_event(
        self,
        run_id: UUID,
        stream: AsyncGenerator[ModelStreamEvent, None],
    ) -> tuple[bool, ModelStreamEvent | None]:
        """让本进程取消信号抢占等待中的 Provider stream read."""

        if await self._cancellation_requested(run_id):
            return True, None
        signal = self._cancel_requests.setdefault(run_id, asyncio.Event())
        next_event = asyncio.create_task(anext(stream))
        cancelled = asyncio.create_task(signal.wait())
        try:
            done, _ = await asyncio.wait(
                {next_event, cancelled}, return_when=asyncio.FIRST_COMPLETED
            )
        except asyncio.CancelledError:
            next_event.cancel()
            cancelled.cancel()
            with suppress(asyncio.CancelledError, StopAsyncIteration):
                await next_event
            with suppress(asyncio.CancelledError):
                await cancelled
            raise
        if cancelled in done and signal.is_set():
            next_event.cancel()
            with suppress(asyncio.CancelledError, StopAsyncIteration):
                await next_event
            return True, None
        cancelled.cancel()
        with suppress(asyncio.CancelledError):
            await cancelled
        try:
            return False, next_event.result()
        except StopAsyncIteration:
            return False, None

    async def _handle_plan_call(
        self,
        run_id: UUID,
        call: ToolCall,
    ) -> AsyncGenerator[AgentEvent, None]:
        """Trusted Run-metadata control; no executor, filesystem or external permission grant."""
        events = await self._state_reader.load(run_id)
        state = reduce_run(events, run_id=run_id)
        if state.status != RunStatus.RUNNING:
            return
        if not any(
            e.type == EventType.TOOL_PROPOSED
            and e.payload.get("call", {}).get("call_id") == call.call_id
            for e in events
        ):
            yield await self._record(
                run_id, EventType.TOOL_PROPOSED, {"call": call.model_dump(mode="json")}
            )
        spec = plan_tool_spec()
        contract = self._tool_contract_snapshot(spec)
        response = next((e for e in reversed(events) if e.type == EventType.MODEL_COMPLETED), None)
        multiple = (
            response is not None
            and sum(c.get("name") == PLAN_TOOL_NAME for c in response.payload.get("tool_calls", []))
            > 1
        )
        prior_started = next(
            (
                e
                for e in events
                if e.type == EventType.TOOL_STARTED and e.payload["call"]["call_id"] == call.call_id
            ),
            None,
        )
        error = None
        if state.task_planning_policy is None:
            error = "plan_not_enabled"
        elif state.task_planning_policy != planning_policy():
            error = "contract_changed_on_recovery"
        elif multiple:
            error = "multiple_plan_updates"
        elif prior_started and (
            prior_started.payload.get("contract") != contract
            or prior_started.payload["call"] != call.model_dump(mode="json")
        ):
            error = "contract_changed_on_recovery"
        if error:
            yield await self._record(
                run_id,
                EventType.TOOL_FAILED,
                {
                    "call": call.model_dump(mode="json"),
                    "error_code": error,
                    "execution_status": "not_executed",
                    "contract": contract,
                    "output": json.dumps(
                        {"error_code": error, **current_plan_view(state)}, ensure_ascii=False
                    ),
                },
            )
            return
        if prior_started is None:
            if not any(
                e.type == EventType.TOOL_AUTHORIZED and e.payload.get("call_id") == call.call_id
                for e in events
            ):
                yield await self._record(
                    run_id,
                    EventType.TOOL_AUTHORIZED,
                    {
                        "call_id": call.call_id,
                        "tool_name": PLAN_TOOL_NAME,
                        "risk_level": spec.risk_level.value,
                        "basis": "internal_run_plan_only",
                    },
                )
            yield await self._record(
                run_id,
                EventType.TOOL_STARTED,
                {
                    "call": call.model_dump(mode="json"),
                    "contract": contract,
                    "idempotency_key": f"{run_id}:{call.call_id}",
                    "recovery": False,
                },
            )
        with self._observability.start_span(
            TOOL_SPAN,
            {
                RUN_ID: str(run_id),
                TOOL_CALL_ID: call.call_id,
                TOOL_NAME: call.name,
            },
        ) as plan_span:
            plan_span.set_io("input", call.arguments)
            outcome = await self._plans.update(
                run_id,
                call,
                self._record_locks.setdefault(run_id, asyncio.Lock()),
            )
            plan_span.set_io("output", outcome.output)
            if outcome.error_code:
                plan_span.set_error(outcome.error_code)
        if outcome.event is not None:
            yield outcome.event
        latest = await self._event_store.load_latest(run_id)
        if latest and latest.type in {
            EventType.RUN_CANCELLED,
            EventType.RUN_COMPLETED,
            EventType.RUN_FAILED,
            EventType.RUN_BUDGET_EXHAUSTED,
        }:
            return
        yield await self._record(
            run_id,
            EventType.TOOL_FAILED if outcome.error_code else EventType.TOOL_COMPLETED,
            {
                "call": call.model_dump(mode="json"),
                "output": json.dumps(outcome.output, ensure_ascii=False),
                "contract": contract,
                "output_format": "complete-v1",
                "idempotency_key": f"{run_id}:{call.call_id}",
                "recovery": prior_started is not None,
                **({"error_code": outcome.error_code} if outcome.error_code else {}),
            },
        )

    async def _handle_call(
        self, run_id: UUID, call: ToolCall
    ) -> AsyncGenerator[tuple[AgentEvent, bool], None]:
        """解析调用并逐条返回事件; bool 只在审批暂停事件上为 true.

        此方法只做工具存在性和权限判断. 真正执行统一委托给 `_execute_call`.
        """

        if call.name == PLAN_TOOL_NAME:
            async for event in self._handle_plan_call(run_id, call):
                yield event, False
            return
        prior_events = await self._state_reader.load(run_id)
        if any(
            event.type == EventType.TOOL_STARTED
            and event.payload.get("call", {}).get("call_id") == call.call_id
            for event in prior_events
        ):
            async with aclosing(self._execute_call(run_id, call)) as delegated_events:
                async for event in delegated_events:
                    yield event, False
            return

        prepared = await self._prepare_call(run_id, call)
        for event in prepared.events:
            yield event, event.type == EventType.RUN_PAUSED
        if not prepared.ready:
            return
        async with aclosing(self._execute_call(run_id, call)) as delegated_events:
            async for event in delegated_events:
                yield event, False

    async def _prepare_call(self, run_id: UUID, call: ToolCall) -> _PreparedToolCall:
        """串行完成 proposal、参数校验和 Policy; 此后才允许考虑并行执行。"""

        events = [
            await self._record(
                run_id,
                EventType.TOOL_PROPOSED,
                {"call": call.model_dump(mode="json")},
            )
        ]
        if INVALID_TOOL_ARGUMENTS_KEY in call.arguments:
            events.append(
                await self._record(
                    run_id,
                    EventType.TOOL_FAILED,
                    {
                        "call": call.model_dump(mode="json"),
                        "output": (
                            "Tool arguments were not a valid JSON object. "
                            "Regenerate the call with complete JSON arguments."
                        ),
                        "error_code": "malformed_json_arguments",
                    },
                )
            )
            return _PreparedToolCall(call=call, events=events, ready=False)
        try:
            spec = self._registry.get(call.name).spec
        except KeyError as error:
            # 模型可能编造工具名. 将错误作为 tool_result 回填, 允许模型自我修正.
            events.append(
                await self._record(
                    run_id,
                    EventType.TOOL_FAILED,
                    {"call": call.model_dump(mode="json"), "output": str(error)},
                )
            )
            return _PreparedToolCall(call=call, events=events, ready=False)

        try:
            self._executor.validate(call)
        except ToolArgumentsError as error:
            events.append(
                await self._record(
                    run_id,
                    EventType.TOOL_FAILED,
                    {
                        "call": call.model_dump(mode="json"),
                        "output": str(error),
                        "error_code": "invalid_arguments",
                        "contract": self._tool_contract_snapshot(spec),
                    },
                )
            )
            return _PreparedToolCall(call=call, events=events, ready=False)

        workspace = await self._workspace_for_run(run_id)
        conversation_id = (await self._state_reader.load(run_id))[0].resolved_conversation_id
        history = await self._state_reader.load_conversation(conversation_id)
        permission, grants = reduce_permissions(history)
        context = ToolExecutionContext(
            run_id=run_id,
            workspace=workspace,
            conversation_id=conversation_id,
            session_authorizations=grants,
            session_permission=permission,
        )
        with self._observability.start_span(
            POLICY_SPAN,
            {
                RUN_ID: str(run_id),
                TOOL_CALL_ID: call.call_id,
                TOOL_NAME: spec.name,
                TOOL_RISK_LEVEL: spec.risk_level.value,
            },
        ) as policy_span:
            decision = await self._policy.evaluate(spec, call, context)
            if spec.risk_level == RiskLevel.R3_DESTRUCTIVE:
                decision = decision.model_copy(
                    update={
                        "outcome": PolicyOutcome.REQUIRE_APPROVAL,
                        "reason": "R3 actions always require explicit approval and confirmation.",
                        "basis": "risk_r3",
                        "authorization_event_id": None,
                    }
                )
            policy_span.set_attribute(POLICY_OUTCOME, decision.outcome.value)
            policy_span.set_attribute(POLICY_BASIS, decision.basis)
        if decision.outcome == PolicyOutcome.DENY:
            events.append(
                await self._record(
                    run_id,
                    EventType.TOOL_DENIED,
                    {
                        "call": call.model_dump(mode="json"),
                        "reason": decision.reason,
                        "contract": self._tool_contract_snapshot(spec),
                    },
                )
            )
            return _PreparedToolCall(call=call, events=events, ready=False)
        if decision.outcome == PolicyOutcome.REQUIRE_APPROVAL:
            preview = self._action_previewer.build(spec, call, workspace)
            events.append(
                await self._record(
                    run_id,
                    EventType.TOOL_ACTION_PREVIEWED,
                    {
                        "call": call.model_dump(mode="json"),
                        "preview": preview.model_dump(mode="json"),
                        "action_digest": preview.action_digest,
                    },
                    sensitivity=SensitivityLevel.RESTRICTED,
                )
            )
            # approval_required 保存待审批调用详情, run.paused 明确阻止循环继续.
            approval_id = uuid4()
            events.append(
                await self._record(
                    run_id,
                    EventType.TOOL_APPROVAL_REQUIRED,
                    {
                        "call": call.model_dump(mode="json"),
                        "risk_level": spec.risk_level.value,
                        "reason": decision.reason,
                        "stage": "approval",
                        "preview": preview.model_dump(mode="json"),
                        "action_digest": preview.action_digest,
                        "contract": self._tool_contract_snapshot(spec),
                    },
                    approval_id=approval_id,
                    sensitivity=SensitivityLevel.RESTRICTED,
                )
            )
            events.append(
                await self._record(
                    run_id,
                    EventType.RUN_PAUSED,
                    {
                        "reason": "tool_approval_required",
                        "call_id": call.call_id,
                        "stage": "approval",
                    },
                    approval_id=approval_id,
                )
            )
            return _PreparedToolCall(
                call=call,
                events=events,
                ready=False,
                paused=True,
            )
        events.append(
            await self._record(
                run_id,
                EventType.TOOL_AUTHORIZED,
                {
                    "call_id": call.call_id,
                    "tool_name": spec.name,
                    "risk_level": spec.risk_level.value,
                    "basis": decision.basis,
                    "authorization_event_id": (
                        str(decision.authorization_event_id)
                        if decision.authorization_event_id is not None
                        else None
                    ),
                },
            )
        )
        return _PreparedToolCall(call=call, events=events, ready=True)

    def _parallel_execution_safe(self, calls: list[ToolCall]) -> bool:
        """只有已知的 R0 无副作用调用才进入并行授权/执行路径。"""

        for call in calls:
            try:
                spec = self._registry.get(call.name).spec
            except KeyError:
                return False
            if spec.risk_level.value != "r0_read_only" or spec.has_side_effects:
                return False
        return True

    async def _handle_calls(
        self, run_id: UUID, calls: list[ToolCall]
    ) -> AsyncGenerator[tuple[AgentEvent, bool], None]:
        if len(calls) == 1:
            async with aclosing(self._handle_call(run_id, calls[0])) as delegated_events:
                async for item in delegated_events:
                    yield item
            return

        prepared: list[_PreparedToolCall] = []
        for call in calls:
            item = await self._prepare_call(run_id, call)
            prepared.append(item)
            for event in item.events:
                yield event, event.type == EventType.RUN_PAUSED
            if item.paused:
                return

        ready = [item.call for item in prepared if item.ready]
        if len(ready) == 1:
            async with aclosing(self._execute_call(run_id, ready[0])) as delegated_events:
                async for event in delegated_events:
                    yield event, False
            return
        if not ready:
            return

        queue: asyncio.Queue[AgentEvent | Exception | None] = asyncio.Queue()

        async def execute(call: ToolCall) -> None:
            try:
                async with aclosing(self._execute_call(run_id, call)) as delegated_events:
                    async for event in delegated_events:
                        await queue.put(event)
            except Exception as error:
                await queue.put(error)
            finally:
                await queue.put(None)

        latest = await self._event_store.load_latest(run_id)
        next_sequence = (latest.sequence if latest else 0) + 1
        buffered: dict[int, AgentEvent] = {}
        tasks = [asyncio.create_task(execute(call)) for call in ready]
        finished = 0
        try:
            while finished < len(tasks):
                item = await queue.get()
                if item is None:
                    finished += 1
                    continue
                if isinstance(item, Exception):
                    raise item
                buffered[item.sequence] = item
                while next_sequence in buffered:
                    yield buffered.pop(next_sequence), False
                    next_sequence += 1
            for sequence in sorted(buffered):
                yield buffered[sequence], False
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _execute_call(self, run_id: UUID, call: ToolCall) -> AsyncGenerator[AgentEvent, None]:
        """Own tool cleanup and persist interruption before releasing the stream.

        Interruption is not proof that external side effects were undone. Keep
        the original execution/idempotency facts and never replay from cleanup.
        """
        try:
            async with aclosing(self._execute_call_unobserved(run_id, call)) as events:
                async for event in events:
                    yield event
        except (asyncio.CancelledError, GeneratorExit):
            facts = await self._event_store.load(run_id)
            started = any(
                event.type == EventType.TOOL_STARTED
                and event.payload.get("call", {}).get("call_id") == call.call_id
                for event in facts
            )
            settled = any(
                event.type in (EventType.TOOL_COMPLETED, EventType.TOOL_FAILED)
                and event.payload.get("call", {}).get("call_id") == call.call_id
                for event in facts
            )
            if started and not settled:
                await self._record(
                    run_id,
                    EventType.TOOL_FAILED,
                    {
                        "call": call.model_dump(mode="json"),
                        "error_code": "execution_interrupted",
                        "output": (
                            "Execution was interrupted during stream cleanup. "
                            "External side effects are unknown; do not assume rollback "
                            "or automatically replay the operation."
                        ),
                        "output_format": "complete-v1",
                    },
                )
            raise

    async def _execute_call_unobserved(
        self, run_id: UUID, call: ToolCall
    ) -> AsyncGenerator[AgentEvent, None]:
        """执行已经获准的工具, 并把成功或失败统一转换成领域事件."""

        prior_events = await self._state_reader.load(run_id)
        if any(e.type == EventType.RUN_SUMMARY_REQUESTED for e in prior_events):
            yield await self._record(
                run_id,
                EventType.TOOL_FAILED,
                {
                    "call": call.model_dump(mode="json"),
                    "output": "Not executed: tools disabled for summary.",
                    "execution_status": "not_executed",
                    "error_code": "summary_only",
                },
            )
            return
        spec = self._registry.get(call.name).spec
        prior_started = next(
            (
                event
                for event in reversed(prior_events)
                if event.type == EventType.TOOL_STARTED
                and event.payload.get("call", {}).get("call_id") == call.call_id
            ),
            None,
        )
        recovery = prior_started is not None
        preconditions: dict[str, str] = {}
        preview_event = next(
            (
                event
                for event in reversed(prior_events)
                if event.type == EventType.TOOL_ACTION_PREVIEWED
                and event.payload.get("call", {}).get("call_id") == call.call_id
            ),
            None,
        )
        if preview_event is not None:
            raw_preview = preview_event.payload.get("preview")
            if isinstance(raw_preview, dict):
                preview_data = cast(dict[str, Any], raw_preview)
                raw_details = preview_data.get("details")
                if isinstance(raw_details, dict):
                    details = cast(dict[str, Any], raw_details)
                    target_sha256 = details.get("target_sha256")
                    if isinstance(target_sha256, str):
                        preconditions["target_sha256"] = target_sha256
        idempotency_key = f"{run_id}:{call.call_id}"
        current_contract = self._tool_contract_snapshot(spec)
        if (
            prior_started is not None
            and prior_started.schema_version >= 14
            and prior_started.payload.get("contract") != current_contract
        ):
            yield await self._record(
                run_id,
                EventType.TOOL_FAILED,
                {
                    "call": call.model_dump(mode="json"),
                    "output": (
                        "Recovery stopped because the registered tool contract differs "
                        "from the contract that began execution."
                    ),
                    "error_code": "contract_changed_on_recovery",
                    "prior_started_event_id": str(prior_started.id),
                    "idempotency_key": idempotency_key,
                    "recovery": True,
                    "contract": current_contract,
                },
            )
            return
        if recovery and spec.has_side_effects and not spec.supports_idempotency:
            yield await self._record(
                run_id,
                EventType.TOOL_FAILED,
                {
                    "call": call.model_dump(mode="json"),
                    "output": (
                        "Recovery suppressed a duplicate execution because the prior "
                        "side-effect outcome is indeterminate and the tool does not "
                        "support idempotency."
                    ),
                    "error_code": "duplicate_execution_suppressed",
                    "idempotency_key": idempotency_key,
                    "recovery": True,
                    "contract": current_contract,
                },
            )
            return
        wait_deadline = None
        if spec.repetition_observation == "expected_wait":
            wait_deadline = (
                datetime.fromisoformat(prior_started.payload["wait_deadline_at"])
                if prior_started and prior_started.payload.get("wait_deadline_at")
                else self._now()
                + timedelta(
                    seconds=min(
                        float(call.arguments.get("max_wait_seconds", 590)),
                        590,
                    )
                )
            )
            run_deadline = reduce_run(prior_events).budget
            if run_deadline and run_deadline.deadline_at:
                wait_deadline = min(wait_deadline, run_deadline.deadline_at)
        yield await self._record(
            run_id,
            EventType.TOOL_STARTED,
            {
                "call": call.model_dump(mode="json"),
                "idempotency_key": idempotency_key,
                "recovery": recovery,
                "contract": current_contract,
                **({"wait_deadline_at": wait_deadline.isoformat()} if wait_deadline else {}),
            },
        )
        progress_queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()

        async def report_progress(progress: ToolProgress) -> None:
            event = await self._record(
                run_id,
                EventType.TOOL_PROGRESS,
                {
                    "call_id": call.call_id,
                    "tool": call.name,
                    "progress": progress.model_dump(mode="json"),
                    "contract_version": spec.version,
                },
            )
            await progress_queue.put(event)

        context = ToolExecutionContext(
            run_id=run_id,
            conversation_id=prior_events[0].resolved_conversation_id,
            workspace=await self._workspace_for_run(run_id),
            skill_snapshot=(
                prior_events[0].payload.get("instruction_snapshot", {}).get("skills", {})
            ),
            idempotency_key=idempotency_key,
            is_recovery=recovery,
            wait_deadline_at=wait_deadline,
            preconditions=preconditions,
            progress_reporter=report_progress,
        )

        async def execute() -> ToolExecutionOutcome:
            try:
                with api_capture_scope(
                    store=self._api_capture,
                    run_id=str(run_id),
                    conversation_id=str(prior_events[0].resolved_conversation_id),
                    tool_call_id=call.call_id,
                    purpose="tool",
                    tool_name=call.name,
                ):
                    return await self._executor.execute_with_artifacts(call, context)
            finally:
                await progress_queue.put(None)

        with self._observability.start_span(
            TOOL_SPAN,
            {
                RUN_ID: str(run_id),
                TOOL_CALL_ID: call.call_id,
                TOOL_NAME: call.name,
                TOOL_RECOVERY: recovery,
                TOOL_CONTRACT_VERSION: spec.version,
                TOOL_RISK_LEVEL: spec.risk_level.value,
                TOOL_SIDE_EFFECT_TYPE: spec.side_effect_type.value,
                TOOL_MAX_RESULT_BYTES: spec.max_result_bytes,
            },
        ) as tool_span:
            tool_span.set_io("input", call.arguments)
            execution = asyncio.create_task(execute())
            try:
                while (progress_event := await progress_queue.get()) is not None:
                    yield progress_event
                outcome = await execution
                output = outcome.output
                tool_span.set_io("output", output)
            except ToolExecutionError as error:
                tool_span.set_error(type(error).__name__)
                source_response = (
                    error.source_response.model_dump(mode="json") if error.source_response else None
                )
                error_output = f"{error.error_type}: {error.public_summary}"
                if source_response is not None:
                    error_output = json.dumps(
                        {
                            "error_type": error.error_type,
                            "guidance": error.public_summary,
                            "source_response": source_response,
                        },
                        ensure_ascii=False,
                    )
                if error.output is not None:
                    error_output = error.output
                tool_span.set_io("output", error_output)
                # 工具失败不会在这里抛穿 Runtime. 失败结果会在下一轮交给模型处理.
                yield await self._record(
                    run_id,
                    EventType.TOOL_FAILED,
                    {
                        "call": call.model_dump(mode="json"),
                        # Tool exception text may contain credentials or remote payloads.
                        # Persist/replay only bounded diagnostics selected by the executor.
                        "output": error_output,
                        "output_format": "complete-v1",
                        "source_response": source_response,
                        "artifact_ids": error.artifact_ids,
                        "error_type": error.error_type,
                        "error_summary": error.public_summary,
                        "idempotency_key": idempotency_key,
                        "recovery": recovery,
                        "contract": self._tool_contract_snapshot(spec),
                    },
                )
            else:
                try:
                    parsed_envelope: Any = json.loads(output)
                except (json.JSONDecodeError, TypeError):
                    parsed_envelope = None
                result_envelope = (
                    cast(dict[str, Any], parsed_envelope)
                    if isinstance(parsed_envelope, dict)
                    else None
                )
                if result_envelope is not None and result_envelope.get("truncated") is True:
                    tool_span.set_attribute(TOOL_RESULT_TRUNCATED, True)
                    total_bytes = result_envelope.get("total_bytes")
                    if isinstance(total_bytes, int):
                        tool_span.set_attribute(TOOL_RESULT_BYTES, total_bytes)
                tool_span.set_attribute(ARTIFACT_COUNT, len(outcome.artifacts))
                tool_span.set_attribute(SOURCE_COUNT, len(outcome.sources))
                if outcome.artifacts:
                    tool_span.set_attribute(
                        ARTIFACT_BYTES,
                        sum(artifact.total_bytes for artifact in outcome.artifacts),
                    )
                for artifact in outcome.artifacts:
                    yield await self._record(
                        run_id,
                        EventType.ARTIFACT_CREATED,
                        {
                            "sha256": artifact.sha256,
                            "total_bytes": artifact.total_bytes,
                            "media_type": artifact.media_type,
                            "filename": artifact.filename,
                            "source_kind": artifact.source_kind,
                            "source_call_id": call.call_id,
                            "deduplicated": artifact.deduplicated,
                            "derived_from": [
                                item.model_dump(mode="json") for item in artifact.derived_from
                            ],
                        },
                        artifact_id=artifact.artifact_id,
                    )
                for source in outcome.sources:
                    source_event_type = (
                        EventType.SOURCE_DISCOVERED
                        if source.kind == SourceReferenceKind.SEARCH_RESULT
                        else EventType.SOURCE_READ
                    )
                    yield await self._record(
                        run_id,
                        source_event_type,
                        {
                            "source_id": source.source_id,
                            "tool": call.name,
                            "call_id": call.call_id,
                            **source.model_dump(mode="json"),
                        },
                    )
                yield await self._record(
                    run_id,
                    EventType.TOOL_COMPLETED,
                    {
                        "call": call.model_dump(mode="json"),
                        "output": output,
                        **(
                            {"human_input_request": outcome.human_input_request}
                            if outcome.human_input_request is not None
                            else {}
                        ),
                        "idempotency_key": idempotency_key,
                        "output_format": "complete-v1",
                        "recovery": recovery,
                        "contract": self._tool_contract_snapshot(spec),
                        "artifact_ids": [artifact.artifact_id for artifact in outcome.artifacts],
                        "artifact_capture_error_types": outcome.artifact_capture_error_types,
                        "source_capture_error_types": outcome.source_capture_error_types,
                        "result_capture_warning": (
                            "Additional artifact capture failed; complete tool output remains "
                            "in this event and can be read via tool-event reference. "
                            "The tool was not rerun."
                            if outcome.artifact_capture_error_types
                            or (
                                result_envelope is not None
                                and result_envelope.get("capture_error") is not None
                            )
                            else None
                        ),
                    },
                )
            finally:
                if not execution.done():
                    execution.cancel()
                    with suppress(asyncio.CancelledError):
                        await execution

    def _v2_summary_forecast(
        self,
        state: RunState,
        budget: RunBudget,
        request: ModelRequest,
        summaries: SummaryIndex,
        protected_calls: frozenset[str],
        pending: list[SummarySource],
    ) -> _SummaryForecast | None:
        """Can the next complete cycle still be summarized at the largest retry cap?"""
        if not isinstance(self._context_compactor, LLMContextCompactor):
            return None
        # Rolling summaries never consume the initiating request, runtime hints,
        # tool schemas or previous runs. They do consume prior rolling summaries.
        source = state.items[1:]
        summary = self._v2_compaction_request(source, state.model, state.run_id, summaries)
        transport = self._v2_summary_transport_request(summary)
        capacity = self._v2_context_budget(transport, budget, summary.max_output_tokens or 4096)
        output = request.max_output_tokens or 4096
        tools = TOOL_BATCH_TOKENS if request.tools and request.tool_choice != "none" else 0
        target = capacity.input_budget - output - tools
        if self._token_estimator.estimate_request(transport) > target and target > 0:
            # Preserve recent results. An older tool digest can avoid rolling
            # compaction, but count it only after rendering the actual receipt.
            masked = self._v2_mask_tool_results(
                summary,
                state.run_id,
                target,
                summaries=summaries,
                source_items=source,
                protected_calls=protected_calls,
                pending=pending,
                summary_view=True,
            )
            transport = self._v2_summary_transport_request(masked)
        return _SummaryForecast(
            self._token_estimator.estimate_request(transport), capacity.input_budget, output, tools
        )

    async def _prepare_v2_context(
        self,
        state: RunState,
        budget: RunBudget,
        history: _V2History,
        run_events: list[AgentEvent],
        runtime_items: list[ModelInputItem],
        forced_threshold: int | None,
    ) -> AsyncGenerator[AgentEvent | _PreparedContext, None]:
        """Recheck the actual model view after tool summaries and rolling compaction."""
        run_id = state.run_id
        selected_prior_messages = list(history.items)
        prepared: ModelRequest | None = None
        threshold: int | None = None
        full_request: ModelRequest | None = None
        forecast: _SummaryForecast | None = None
        # Count model batches, not individual calls. Rebuild from events so steering,
        # retries and resume do not reset protection. Only rolling compaction may
        # shorten this tail, and only at complete cycle boundaries.
        batches = (
            event.payload["tool_calls"]
            for event in reversed(run_events)
            if event.type == EventType.MODEL_COMPLETED and event.payload.get("tool_calls")
        )
        recent_calls: frozenset[str] = frozenset(
            call["call_id"] for batch in islice(batches, _RECENT_MODEL_CYCLES) for call in batch
        )
        for _ in range(64):
            selected_prior_messages = list(history.items)
            context_state = state.model_copy(
                update={"items": [*selected_prior_messages, *state.items]}
            )
            full_request = self._context_builder.build(context_state, self._specs_for_state(state))
            full_request = self._with_runtime_items(full_request, runtime_items, state)
            output_reservation = self._effective_output_cap(full_request, budget) or 4_096
            full_request = full_request.model_copy(update={"max_output_tokens": output_reservation})
            capacity = self._v2_context_budget(full_request, budget, output_reservation)
            threshold = capacity.input_budget
            if forced_threshold is not None:
                threshold = min(
                    threshold,
                    forced_threshold,
                )
            if threshold <= 0:
                break
            # Masking is a pure planning pass. Only infer for newly selected results,
            # then check the real rendered size including provenance and guidance.
            while True:
                pending: list[SummarySource] = []
                prepared = self._v2_mask_tool_results(
                    full_request,
                    run_id,
                    threshold,
                    summaries=history.tool_summaries,
                    source_items=context_state.items,
                    protected_calls=recent_calls,
                    pending=pending
                    if isinstance(self._context_compactor, LLMContextCompactor)
                    else None,
                )
                if not pending:
                    forecast = self._v2_summary_forecast(
                        state, budget, full_request, history.tool_summaries, recent_calls, pending
                    )
                if not pending:
                    break
                # Only pay for the next result after measuring this one's real saving.
                summary_event = await self._summarize_tool_result(
                    pending[0], state, budget, history.tool_summaries
                )
                if summary_event is not None:
                    yield summary_event
                    await self._refresh_projection(run_id, state, run_events)
                if self._preparation_interrupted(state):
                    return
            prepared = self._fit_output_continuation(prepared, threshold)
            if self._v2_request_fits(prepared, threshold):
                final_capacity = self._v2_context_budget(prepared, budget, output_reservation)
                if self._token_estimator.estimate_request(prepared) > final_capacity.input_budget:
                    forced_threshold = final_capacity.input_budget
                    prepared = None
                    continue
                if not forecast or not forecast.excess:
                    break
            if self._context_compactor is None:
                prepared = None
                break
            event = None
            # A round is user request + assistant response, including tools.
            # Current run counts as one round, even before its final response.
            # Compacting prior runs cannot reduce the current run's summary request.
            minimum = max(0, self._token_estimator.estimate_request(prepared) - threshold)
            prior_attempts: set[int] = set()
            for keep_rounds in () if forecast and forecast.excess else (3, 2, 1):
                event = await self._v2_compact_prior(
                    run_id,
                    history,
                    keep_recent_rounds=keep_rounds,
                    budget=budget,
                    attempted=prior_attempts,
                    minimum_reduction=minimum,
                )
                if event is not None:
                    break
                latest = await self._state_reader.load(run_id)
                if latest and latest[-1].type == EventType.CONTEXT_COMPACTION_FAILED:
                    if latest[-1].payload.get("reason") not in {
                        "summary_insufficient_reduction",
                        "summary_recovery_overflow",
                    }:
                        break
            latest = await self._state_reader.load(run_id)
            failed = latest and latest[-1].type == EventType.CONTEXT_COMPACTION_FAILED
            # If prior runs alone cannot supply the saving, a longer current
            # execution may still do so. Never retry schema or provider failures.
            if event is None and (
                not failed
                or latest[-1].payload.get("reason")
                in {
                    "summary_insufficient_reduction",
                    "summary_recovery_overflow",
                }
            ):
                event = await self._v2_compact_current(
                    run_id,
                    state,
                    history.tool_summaries,
                    minimum_reduction=minimum,
                    forecast_excess=forecast.excess if forecast else 0,
                )
            # Index backfill can append summary events before the compaction event.
            previous_count = len(run_events)
            await self._refresh_projection(run_id, state, run_events)
            for added in run_events[previous_count:]:
                if added.type in (
                    EventType.TOOL_RESULT_SUMMARY,
                    EventType.CONTEXT_COMPACTION_FAILED,
                ):
                    yield added
            if event is None:
                if run_events and run_events[-1].type == EventType.CONTEXT_COMPACTION_FAILED:
                    failure = run_events[-1].payload
                    reason = failure.get("reason", "summary_failed")
                    yield await self._record(
                        run_id,
                        EventType.RUN_FAILED,
                        {
                            "trigger": "summary_forecast"
                            if forecast and forecast.excess
                            else "context_window",
                            "reason": reason,
                            "error": f"{reason}: {failure['error']}",
                            "retry_count": failure.get("retry_count", 0),
                        },
                    )
                    return
                prepared = None
                break
            yield event
            prepared = None
        if self._preparation_interrupted(state):
            return
        if prepared is None and forecast and forecast.excess:
            async for event in self._emit_budget_exhausted(
                run_id,
                dimension="summary_context_window",
                limit=max(1, forecast.input_budget),
                observed=forecast.required,
                estimated_next_input=forecast.input_tokens,
            ):
                yield event
            return
        if prepared is None or not self._v2_request_fits(prepared, threshold or 0):
            async for event in self._emit_budget_exhausted(
                run_id,
                dimension="context_window",
                limit=max(1, threshold or 0),
                observed=self._token_estimator.estimate_request(
                    cast(ModelRequest, prepared or full_request)
                ),
            ):
                yield event
            return
        yield _PreparedContext(prepared, threshold, selected_prior_messages)

    @staticmethod
    def _preparation_interrupted(state: RunState) -> bool:
        return state.status != RunStatus.RUNNING or bool(state.pending_steering)

    async def _summarize_tool_result(
        self,
        source: SummarySource,
        state: RunState,
        budget: RunBudget,
        summaries: SummaryIndex,
    ) -> AgentEvent | None:
        """One optional inference per saved result. Never execute a tool or alter its event."""
        compactor = self._context_compactor
        if source.key in summaries or not isinstance(compactor, LLMContextCompactor):
            return None
        summaries[source.key] = None
        if await self._cancellation_requested(state.run_id):
            raise _RunCancelled
        cap = budget.max_output_tokens_per_call or 1024
        request = compactor.tool_summary_request(source.message(state.items), cap)
        output = request.max_output_tokens or cap
        capacity = self._v2_context_budget(request, budget, output)
        # Never start another compaction to make room for this auxiliary request.
        if not self._v2_request_fits(request, capacity.input_budget):
            return None
        estimated = self._token_estimator.estimate_request(request)
        if (
            budget.max_total_tokens is not None
            and estimated + output > budget.max_total_tokens - state.usage.total_tokens
        ):
            return None
        affordable = self._affordable_output_tokens(budget, state, estimated_input=estimated)
        if affordable is not None and affordable < output:
            return None
        remaining = self._remaining_wall_time(budget)
        timeout = self._options.model_call_timeout_seconds
        if remaining is not None:
            timeout = min(timeout, remaining)
        if timeout <= 0:
            return None
        request = request.model_copy(
            update={
                "estimated_input_tokens": estimated,
                "remaining_cost_usd": (
                    budget.max_cost_usd - state.estimated_cost_usd
                    if budget.max_cost_usd is not None
                    else None
                ),
                "require_prompt_caching": budget.require_prompt_caching,
            }
        )
        usage = TokenUsage()
        digest = None
        failure = None
        try:
            with api_capture_scope(
                store=self._api_capture,
                run_id=str(state.run_id),
                conversation_id=str(state.conversation_id),
                model_call_id=str(uuid4()),
                purpose="tool_result_summary",
            ):
                async with asyncio.timeout(timeout):
                    response = await compactor.generate_tool_summary(request)
            usage = response.usage
            if response.stop_reason == "output_limit" or response.tool_calls:
                raise ValueError("Incomplete tool summary.")
            digest = await asyncio.to_thread(
                ToolSummary.model_validate_json,
                response.final_text or "",
            )
        except Exception as error:
            # Never put a provider's error body or invalid model JSON in the tool view.
            failure = type(error).__name__
        if await self._cancellation_requested(state.run_id):
            raise _RunCancelled
        event = await self._record(
            state.run_id,
            EventType.TOOL_RESULT_SUMMARY,
            {
                "source_run_id": str(source.key[0]),
                "call_id": source.key[1],
                "tool": source.tool,
                "model": request.model,
                "prompt_version": TOOL_SUMMARY_VERSION,
                "digest": digest.model_dump() if digest else None,
                "error_type": failure,
                "usage": usage.model_dump(mode="json"),
                "estimated_cost_usd": str(self._usage_cost(budget.pricing, usage)),
            },
        )
        summaries[source.key] = digest
        return event

    def _v2_mask_tool_results(
        self,
        request: ModelRequest,
        run_id: UUID,
        input_budget: int,
        *,
        summaries: SummaryIndex | None = None,
        pending: list[SummarySource] | None = None,
        source_items: list[ModelInputItem] | None = None,
        cached_only: bool = False,
        summary_view: bool = False,
        protected_calls: frozenset[str] = frozenset(),
    ) -> ModelRequest:
        """按时间替换模型视图中的旧结果, 不改写原始事件。"""

        def fits(view: ModelRequest) -> bool:
            if summary_view:
                view = self._v2_summary_transport_request(view)
            return self._v2_request_fits(view, input_budget)

        if not cached_only and fits(request):
            return request
        items = [item.model_copy(deep=True) for item in request.items]
        candidate = request.model_copy(update={"items": items})
        references = getattr(self, "_reference_tools", REFERENCE_TOOLS) | {
            spec.name for spec in request.tools if spec.result_mode == "reference"
        }
        arguments_by_call = {
            (item.source_run_id or run_id, item.call_id): item.arguments or {}
            for item in items
            if item.kind == "tool_call"
        }
        # Model delivery may already contain a preview, formatting or a trust
        # boundary. Measure the saved output that tool_result_read will open.
        originals = {
            (src.source_run_id or run_id, src.call_id): src.content
            for src in (source_items if source_items is not None else request.items)
            if src.kind == "tool_result" and src.call_id and src.content is not None
        }
        for item in items:
            if (
                item.kind != "tool_result"
                or not item.content
                or item.batch_omitted
                or item.tool_recovery_error
            ):
                continue
            source_run = item.source_run_id or run_id
            if source_run == run_id and item.call_id in protected_calls:
                continue
            key = (source_run, item.call_id or "")
            digest = summaries.get(key) if summaries else None
            if cached_only and digest is None:
                continue
            ref: str | None = None
            recoverable = True
            stream_refs: dict[str, str] = {}
            partial = False
            arguments = arguments_by_call.get((source_run, item.call_id), {})
            source = source_labels(item.name or "", arguments, {})
            typed_envelope: dict[str, Any] = {}
            try:
                envelope = decode_tool_result(unwrap_tool_data(item.content))
                if isinstance(envelope, dict):
                    typed_envelope = cast(dict[str, Any], envelope)
                    source = source_labels(item.name or "", arguments, typed_envelope)
                    if typed_envelope.get("old_tool_result_cleared") is True:
                        continue
                    partial = (
                        typed_envelope.get("delivery_status") == "partial"
                        or typed_envelope.get("truncated") is True
                        or typed_envelope.get("has_more") is True
                    )
                    if (
                        typed_envelope.get("truncated") is True
                        and typed_envelope.get("recoverable") is False
                    ):
                        recoverable = False
                    candidate_ref = typed_envelope.get("result_ref")
                    if isinstance(candidate_ref, str):
                        ref = candidate_ref
                    for stream_name in ("stdout", "stderr"):
                        stream_ref = typed_envelope.get(f"{stream_name}_ref")
                        if isinstance(stream_ref, str):
                            stream_refs[stream_name] = stream_ref
            except (TypeError, ValueError):
                pass
            event_ref = f"tool-event://{source_run}/{item.call_id}"
            if recoverable and ref is None and item.call_id is not None:
                ref = event_ref
            image_locations = image_recovery_locations(item)
            original_cost = self._token_estimator.estimate_items([item])
            should_summarize = (
                pending is not None
                and item.call_id
                and recoverable
                and not image_locations
                and (summaries is None or key not in summaries)
                and original_cost > 300
            )
            original = item.content
            raw = originals.get(key)
            # External refs can point to data other than the event envelope.
            # Keep the delivered file range (possibly a preview). Only the saved
            # result's size is measured against the entire original event.
            access = (
                reference_metadata(raw, arguments)
                if item.name in references and not item.is_error and raw
                else {}
            )
            if (
                item.name == "read_text_file"
                and not item.is_error
                and "range_in_saved_result" in typed_envelope
            ):
                access = reference_metadata(item.content, arguments)
            if access:
                span = access.get("range_in_saved_result", {})
                partial = (
                    partial
                    or "search" in access
                    or span.get("has_more", False)
                    or (span.get("start_line", 1) != 1 or "cursor" in arguments)
                )
            size = (
                readable_size(raw, tool_name=item.name)
                if not access
                and recoverable
                and raw is not None
                and ref == event_ref
                and not image_locations
                else {}
            )
            if (
                item.name == "read_text_file"
                and not item.is_error
                and ("start_line" in arguments or "line_count" in arguments)
            ):
                partial = True
            item.content = render_tool_result(
                {
                    "old_tool_result_cleared": True,
                    "tool": item.name,
                    "status": item.tool_execution_status
                    or ("failed" if item.is_error else "completed"),
                    **source_fields(item.name or "", source),
                    **(
                        access
                        or ({"saved_result": {"ref": ref, **size}} if recoverable and ref else {})
                    ),
                    **({"stream_refs": stream_refs} if stream_refs else {}),
                    "recoverable": recoverable,
                    **(
                        {"current_context_view": "summarized", **digest.model_dump()}
                        if digest
                        else {}
                    ),
                    **({"summary_scope": "partial"} if digest and partial else {}),
                    **(
                        {
                            "image_locations": image_locations,
                            "visual_evidence": "pixels_omitted_read_image_again",
                        }
                        if image_locations
                        else {}
                    ),
                    "guidance": (
                        "Image pixels are not present. Use view_image or view_pdf_page "
                        "with image_locations to inspect them again; reading result text "
                        "alone does not restore visual evidence."
                        if image_locations
                        else (SUMMARY_GUIDANCE if digest else REREAD_GUIDANCE)
                        if recoverable
                        else "Original capture failed; omitted content is unavailable."
                    ),
                },
            )
            # Include the complete envelope, not just the digest. This applies
            # equally to cached summaries and to the no-digest recovery notice.
            if self._token_estimator.estimate_items([item]) >= original_cost:
                item.content = original
                continue
            if summary_view or cached_only:
                before = item.model_copy(update={"content": original})
                estimate = self._token_estimator.estimate_items
                if estimate([LLMContextCompactor.history_item(item)]) >= estimate(
                    [LLMContextCompactor.history_item(before)]
                ):
                    item.content = original
                    continue
            if should_summarize and pending is not None and item.call_id:
                pending.append(
                    SummarySource(key, item.name or "", arguments, item.is_error, original)
                )
            if cached_only:
                continue
            if fits(candidate):
                return candidate
        return candidate

    def _v2_request_fits(self, request: ModelRequest, input_budget: int) -> bool:
        if self._token_estimator.estimate_request(request) > input_budget:
            return False
        limits_for = getattr(self._provider, "context_media_limits", None)
        if callable(limits_for):
            limits = cast(Callable[[ModelRequest], ContextMediaLimits], limits_for)(request)
            return limits.fits(request)
        return True

    def _tool_delivery_items(
        self,
        items: list[ModelInputItem],
        run_id: UUID,
        model: str = "",
    ) -> list[ModelInputItem]:
        specs = {spec.name: spec for spec in self._registry.specs()}
        return project_tool_batches(
            items, run_id, specs, self._token_estimator, model, for_summary=True
        )

    def _v2_compaction_request(
        self,
        items: list[ModelInputItem],
        model: str,
        run_id: UUID,
        summaries: SummaryIndex,
    ) -> ModelRequest:
        """Build the summary request used for preflight capacity checks."""

        source_items = items
        items = self._tool_delivery_items(source_items, run_id, model)
        if summaries:
            # Reuse even when this shorter segment would fit unmasked. The manifest
            # and fingerprints still come from the original events.
            items = self._v2_mask_tool_results(
                ModelRequest(model=model, instructions="", items=items),
                run_id,
                0,
                summaries=summaries,
                cached_only=True,
                source_items=source_items,
            ).items
        request_for = getattr(self._context_compactor, "request_for", None)
        if callable(request_for):
            return cast(Callable[[list[ModelInputItem]], ModelRequest], request_for)(items)
        return ModelRequest(
            model=model,
            instructions="Update the structured history summary using the new messages.",
            items=items,
            tools=[],
            max_output_tokens=self._options.max_output_tokens_per_call or 4_096,
        )

    def _v2_summary_transport_request(self, request: ModelRequest) -> ModelRequest:
        """Check the actual provider payload after tool-result masking."""

        transport_for = getattr(self._context_compactor, "transport_request_for", None)
        if callable(transport_for):
            return cast(Callable[[list[ModelInputItem]], ModelRequest], transport_for)(
                request.items
            )
        return request

    @staticmethod
    def _effective_output_cap(request: ModelRequest, budget: RunBudget) -> int | None:
        caps = [
            value
            for value in (request.max_output_tokens, budget.max_output_tokens_per_call)
            if value is not None
        ]
        return min(caps) if caps else None

    def _fit_output_continuation(self, request: ModelRequest, threshold: int) -> ModelRequest:
        """Keep full delivered output in events; only its recent tail needs replaying.

        This is a projection of already delivered answer text, not truncation of
        user requirements, tool evidence, or the answer ultimately persisted.
        """
        if self._token_estimator.estimate_request(request) <= threshold:
            return request
        for index, item in enumerate(request.items):
            if not (item.output_continuation and item.role == "assistant" and item.content):
                continue
            content = item.content
            marker = (
                "[Earlier answer text has already been delivered and is omitted from this "
                "request to leave context room. Do not repeat it. Continue after this tail:]\n"
            )

            def tail_request(
                length: int,
                *,
                content: str = content,
                marker: str = marker,
                index: int = index,
                item: ModelInputItem = item,
            ) -> ModelRequest:
                tail = content[-length:] if length else ""
                return request.model_copy(
                    update={
                        "items": [
                            *request.items[:index],
                            item.model_copy(update={"content": marker + tail}),
                            *request.items[index + 1 :],
                        ]
                    }
                )

            low, high = 0, len(content)
            while low < high:
                middle = (low + high + 1) // 2
                if self._token_estimator.estimate_request(tail_request(middle)) <= threshold:
                    low = middle
                else:
                    high = middle - 1
            if low:
                return tail_request(low)
        return request

    def _v2_context_budget(
        self, request: ModelRequest, budget: RunBudget, output_reservation: int
    ) -> ContextBudget:
        """Use the currently eligible route's window when the provider exposes it."""

        prepared = request.model_copy(
            update={
                "max_output_tokens": output_reservation,
                "estimated_input_tokens": self._token_estimator.estimate_request(request),
                "reasoning_effort": budget.reasoning_effort,
                "task_difficulty": budget.task_difficulty
                or self._task_difficulty(
                    self._task_signal_tokens(request),
                    budget.reasoning_effort,
                ),
                "remaining_cost_usd": (
                    budget.max_cost_usd if budget.max_cost_usd is not None else None
                ),
            }
        )
        budget_for = getattr(self._provider, "context_budget", None)
        route_key_for = getattr(self._provider, "context_route_key", None)
        route_key = (
            cast(Callable[[ModelRequest], str], route_key_for)(prepared)
            if callable(route_key_for)
            else prepared.model
        )
        if callable(budget_for):
            capacity = cast(Callable[[ModelRequest], ContextBudget], budget_for)(prepared)
        else:
            capacity = ContextBudget(
                context_window_tokens=self._options.model_context_window_tokens,
                max_output_tokens=output_reservation,
                max_input_tokens=self._options.model_max_input_tokens,
                context_window_is_input_only=self._options.model_context_window_is_input_only,
            )
        return replace(
            capacity,
            observed_underestimation_tokens=self._token_calibrator.p99_underestimate(route_key),
        )

    def _with_terminal_task_reminder(
        self, request: ModelRequest, state: RunState, budget: RunBudget
    ) -> ModelRequest:
        """Optional duplication must not defeat the existing input/output budget."""
        if not request.items or request.items[-1].role != "user":
            return request
        last = request.items[-1]
        candidate = request.model_copy(
            update={
                "items": [
                    *request.items[:-1],
                    last.model_copy(
                        update={
                            "content": (
                                (last.content or "") + "\n\n" + _terminal_task_reminder(state)
                            )
                        }
                    ),
                ]
            }
        )
        output = request.max_output_tokens or budget.max_output_tokens_per_call or 4_096
        estimated = self._token_estimator.estimate_request(candidate)
        capacity = self._v2_context_budget(candidate, budget, output)
        if estimated > capacity.input_budget:
            return request
        if (
            budget.max_total_tokens is not None
            and estimated + output > budget.max_total_tokens - state.usage.total_tokens
        ):
            return request
        return candidate

    async def _v2_compact_prior(
        self,
        run_id: UUID,
        history: _V2History,
        *,
        keep_recent_rounds: int = 0,
        budget: RunBudget | None = None,
        attempted: set[int] | None = None,
        minimum_reduction: int = 0,
    ) -> AgentEvent | None:
        """将最旧的一批完整跨 Run 消息与已有摘要增量合并。"""

        if not history.raw_messages or self._context_compactor is None:
            return None
        # Keep recent complete user-initiated rounds, not a number of items/messages.
        # Explicit manual compaction uses zero: there is no active user round then.
        starts = [
            index for index, message in enumerate(history.raw_messages) if message.role == "user"
        ]
        protected_prior = max(0, keep_recent_rounds - 1)
        eligible_end = (
            starts[-protected_prior]
            if protected_prior and len(starts) >= protected_prior
            else 0
            if protected_prior
            else len(history.raw_messages)
        )
        # Prefer small complete-round batches. Never summarize only the user half.
        ends = [index for index in starts if 0 < index <= eligible_end]
        if eligible_end:
            ends.append(eligible_end)
        # A Run-local summary can already cover some projected messages. Their
        # explicitly empty groups must not become an empty compaction batch.
        ends = [
            end
            for end in ends
            if any(
                history.items_by_message_id.get(message.event_id) != []
                for message in history.raw_messages[:end]
            )
        ]
        if not ends:
            return None
        # Under automatic pressure try each complete eligible prefix at most once.
        # An explicit /compact retains its existing small-batch behavior.
        source_end = (
            max(ends)
            if attempted is not None
            else max((end for end in ends if end <= 4), default=min(ends))
        )
        segment = history.raw_messages[:source_end]
        previous = history.items[0] if history.summary_event_id is not None else None
        source_items: list[ModelInputItem] = []
        source_request: ModelRequest | None = None
        bounded: ModelRequest | None = None
        while segment:
            raw_items = _flatten_history_items(history.items_by_message_id, segment)
            source_items = ([previous] if previous is not None else []) + raw_items
            source_request = self._v2_compaction_request(
                source_items,
                "compaction",
                run_id,
                history.tool_summaries,
            )
            capacity = self._v2_context_budget(
                self._v2_summary_transport_request(source_request),
                budget or self._default_budget(),
                source_request.max_output_tokens or 4_096,
            )
            bounded = self._v2_mask_tool_results(
                source_request,
                run_id,
                capacity.input_budget,
                source_items=source_items,
                summary_view=True,
            )
            if (
                self._token_estimator.estimate_request(self._v2_summary_transport_request(bounded))
                <= capacity.input_budget
            ):
                break
            ends = [end for end in ends if end < len(segment)]
            segment = history.raw_messages[: max(ends)] if ends else []
        if not segment or source_request is None or bounded is None:
            return None
        if attempted is not None:
            if attempted and len(segment) <= max(attempted):
                return None
            attempted.add(len(segment))
        source_ids = [*history.covered_message_ids, *(m.event_id for m in segment)]
        fingerprint = hashlib.sha256(
            json.dumps(
                [
                    {
                        "event_id": str(message_id),
                        "role": history.message_by_id[message_id].role,
                        "content": history.message_by_id[message_id].content,
                    }
                    for message_id in source_ids
                ],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        source = {
            "message_event_ids": [str(value) for value in source_ids],
            "message_count": len(source_ids),
            "new_message_event_ids": [str(message.event_id) for message in segment],
            "previous_summary_event_id": (
                str(history.summary_event_id) if history.summary_event_id else None
            ),
            "contains_summary": previous is not None,
            "includes_tool_history": True,
            "sha256": fingerprint,
            "retention": {
                "preferred_rounds": 3,
                "kept_recent_rounds": keep_recent_rounds,
                "includes_current_round": keep_recent_rounds > 0,
                "reason": "capacity_pressure" if keep_recent_rounds else "explicit_compaction",
            },
        }
        result = None
        try:
            manifest = await collect_manifest(source_items, run_id, self._event_store.load)
            ceiling = 0
            if attempted is not None:
                reserve = self._options.context_recovery_index_max_tokens if manifest else 0
                ceiling = (
                    self._token_estimator.estimate_items(source_request.items)
                    - max(1, minimum_reduction)
                    - reserve
                )
                source.update(recovery_reserve=reserve, replacement_budget=ceiling)
                if ceiling <= 0:
                    raise _InsufficientReduction("History is too small after reserving recovery.")
            result = await self._compact_with_capture(run_id, bounded.items, budget)
            if attempted is not None:
                base = self._v2_image_recovery_summary(result.replacement, source_items, run_id)
                if self._token_estimator.estimate_items([base]) > ceiling:
                    raise _InsufficientReduction("Conversation summary exceeds replacement budget.")
            if manifest is not None:
                await self._complete_recovery_index(manifest, history.tool_summaries, result.usage)
            replacement, recovery_payload = self._v2_recovery_replacement(
                result.replacement,
                source_items,
                run_id,
                manifest,
                visible_items=source_request.items,
            )
            if attempted is not None and self._token_estimator.estimate_items(
                [replacement]
            ) > self._token_estimator.estimate_items(source_request.items) - max(
                1, minimum_reduction
            ):
                raise _InsufficientReduction("Assembled conversation summary is too large.")
        except _RunCancelled:
            raise
        except Exception as error:
            await self._record(
                run_id,
                EventType.CONTEXT_COMPACTION_FAILED,
                {
                    "scope": "conversation",
                    "source": source,
                    "validation": result.validation if result else {},
                    "usage": (
                        result.usage.model_dump(mode="json") if result and result.usage else None
                    ),
                    **_summary_failure(error),
                },
            )
            return None
        if not await self._v2_summary_reduces_context(
            run_id, source_request.items, replacement, source, result.usage
        ):
            return None
        replacement = replacement.model_copy(
            update={
                "role": "user",
                "context_origin": "compacted_summary",
                "context_trust": "structure_validated_untrusted",
            }
        )
        event = await self._record(
            run_id,
            EventType.CONVERSATION_CONTEXT_COMPACTED,
            {
                "scope": "conversation",
                "strategy": "rolling_summary_v2",
                "source": source,
                "compactor": {
                    "name": result.compactor,
                    "model": result.model,
                    "prompt_version": result.prompt_version,
                },
                "summary": result.summary,
                "replacement": replacement.model_dump(mode="json"),
                **recovery_payload,
                "usage": result.usage.model_dump(mode="json") if result.usage else None,
                "validation": result.validation,
                "trust_level": result.trust_level,
                "nesting_depth": 1,
            },
        )
        history.summary_event_id = event.id
        history.covered_message_ids = source_ids
        history.raw_messages = history.raw_messages[len(segment) :]
        history.items = [
            replacement,
            *_flatten_history_items(history.items_by_message_id, history.raw_messages),
        ]
        return event

    async def _v2_compact_current(
        self,
        run_id: UUID,
        state: RunState,
        summaries: SummaryIndex | None = None,
        *,
        minimum_reduction: int = 0,
        forecast_excess: int = 0,
    ) -> AgentEvent | None:
        if self._context_compactor is None or len(state.items) < 3:
            return None
        # Preserve this Run's initiating user request in original form.
        source_start = 1
        latest_user = max(
            (
                index
                for index, item in enumerate(state.items)
                if item.kind == "message"
                and item.role == "user"
                and item.context_origin == "original"
            ),
            default=0,
        )
        if latest_user >= source_start and not any(
            item.context_origin == "original" for item in state.items[source_start:latest_user]
        ):
            # A correction can immediately follow the initiating request (or an
            # older summary). Preserve both and compact work AFTER the correction,
            # rather than either swallowing it or disabling compaction altogether.
            source_start = latest_user + 1
        # Within one long user round, preserve recent model/tool cycles as well.
        # Relax the tail if even removing an older prefix cannot free enough space.
        starts = [source_start]
        for index in range(source_start + 1, len(state.items)):
            if (
                state.items[index - 1].kind == "tool_result"
                and state.items[index].kind != "tool_result"
            ):
                starts.append(index)
            elif (
                state.items[index].kind == "message"
                and state.items[index].role == "user"
                and state.items[index].context_origin == "original"
            ):
                starts.append(index)
        if summaries is None:
            summaries = summary_index(await self._state_reader.load(run_id), {run_id})
        previous_end = source_start
        attempts: list[dict[str, Any]] = []
        for kept_cycles in range(_RECENT_MODEL_CYCLES, -1, -1):
            if len(starts) <= kept_cycles:
                continue
            # Last resort: include the newest completed tool batch in the rolling
            # summary. Never compact a trailing user message or unfinished response.
            if kept_cycles == 0 and state.items[-1].kind != "tool_result":
                continue
            source_end = self._v2_complete_tool_boundary(
                state.items, source_start, starts[-kept_cycles] if kept_cycles else len(state.items)
            )
            if latest_user >= source_start:
                source_end = self._v2_complete_tool_boundary(
                    state.items, source_start, min(source_end, latest_user)
                )
            if (
                source_start < source_end < len(state.items)
                and state.items[source_end - 1].kind == "reasoning"
                and state.items[source_end].kind in {"tool_call", "message"}
            ):
                source_end -= 1
            if source_end <= previous_end:
                continue
            previous_end = source_end
            source_items = list(state.items[source_start:source_end])
            if not any(item.context_origin == "original" for item in source_items):
                continue
            source_request = self._v2_compaction_request(
                source_items, state.model, run_id, summaries
            )
            try:
                manifest = await collect_manifest(source_items, run_id, self._event_store.load)
            except Exception as error:
                await self._record(
                    run_id,
                    EventType.CONTEXT_COMPACTION_FAILED,
                    {"scope": "run", **_summary_failure(error)},
                )
                return None
            reserve = self._options.context_recovery_index_max_tokens if manifest else 0
            # Evaluate the two constraints in their own units. The summary wire
            # format wraps calls/results as text; neither view includes fixed prompts.
            visible = self._token_estimator.estimate_items(source_request.items)
            wire = self._token_estimator.estimate_items(
                self._v2_summary_transport_request(source_request).items
            )
            ceiling = min(visible - max(1, minimum_reduction), wire - forecast_excess) - reserve
            plan: dict[str, Any] = {
                "kept_model_cycles": kept_cycles,
                "item_end_exclusive": source_end,
                "visible_tokens": visible,
                "history_tokens": wire,
                "required_main_reduction": minimum_reduction,
                "required_forecast_reduction": forecast_excess,
                "recovery_reserve": reserve,
                "replacement_budget": ceiling,
            }
            attempts.append(plan)
            if ceiling <= 0:
                plan["skipped"] = "insufficient_space"
                continue
            outcome = await self._v2_attempt_current(
                run_id,
                state,
                summaries,
                source_items,
                source_request,
                manifest,
                source_start,
                source_end,
                kept_cycles,
                attempts,
                ceiling,
            )
            if outcome.type == EventType.CONTEXT_COMPACTED:
                return outcome
            if outcome.payload["reason"] not in {
                "summary_insufficient_reduction",
                "summary_recovery_overflow",
            }:
                return None
            if await self._cancellation_requested(run_id):
                raise _RunCancelled
            if state.budget and self._deadline_expired(state.budget):
                return None
        if attempts and all("skipped" in plan for plan in attempts):
            await self._record(
                run_id,
                EventType.CONTEXT_COMPACTION_FAILED,
                {
                    "scope": "run",
                    "reason": "summary_insufficient_reduction",
                    "error": "No complete prefix fits with recovery reserved.",
                    "attempts": attempts,
                },
            )
        return None

    async def _v2_attempt_current(
        self,
        run_id: UUID,
        state: RunState,
        summaries: SummaryIndex,
        source_items: list[ModelInputItem],
        source_request: ModelRequest,
        manifest: ToolResultRecoveryManifest | None,
        source_start: int,
        source_end: int,
        kept_cycles: int,
        attempts: list[dict[str, Any]],
        ceiling: int,
    ) -> AgentEvent:
        capacity = self._v2_context_budget(
            self._v2_summary_transport_request(source_request),
            state.budget or self._default_budget(),
            source_request.max_output_tokens or 4_096,
        )
        bounded = self._v2_mask_tool_results(
            source_request,
            run_id,
            capacity.input_budget,
            source_items=source_items,
            summary_view=True,
        )
        transport_tokens = self._token_estimator.estimate_request(
            self._v2_summary_transport_request(bounded)
        )
        if transport_tokens > capacity.input_budget:
            return await self._record(
                run_id,
                EventType.CONTEXT_COMPACTION_FAILED,
                {
                    "scope": "run",
                    "reason": "summary_context_window",
                    "attempts": list(attempts),
                    "error": "Rendered summary request exceeds its input budget.",
                    "input_tokens": transport_tokens,
                    "input_budget": capacity.input_budget,
                    "fallback": "capacity_error",
                },
            )
        fingerprint = hashlib.sha256(
            json.dumps(
                [item.model_dump(mode="json") for item in source_items],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        source = {
            "item_start": source_start,
            "item_end_exclusive": source_end,
            "attempts": list(attempts),
            "item_count": source_end - source_start,
            "summary_input_tokens": transport_tokens,
            "summary_input_budget": capacity.input_budget,
            "contains_summary": any(
                item.context_origin == "compacted_summary" for item in source_items
            ),
            "sha256": fingerprint,
            "through_event_sequence": state.last_sequence,
            "retention": {
                "preferred_model_cycles": _RECENT_MODEL_CYCLES,
                "kept_model_cycles": kept_cycles,
                "current_user_request_preserved": True,
            },
        }
        result = None
        try:
            result = await self._compact_with_capture(run_id, bounded.items, state.budget)
            base = self._v2_image_recovery_summary(result.replacement, source_items, run_id)
            generated = self._token_estimator.estimate_items([base])
            source["generated_tokens"] = generated
            if generated > ceiling:
                raise _InsufficientReduction(
                    f"Summary needs {generated} tokens, only {ceiling} available after reservation."
                )
            if manifest is not None:
                await self._complete_recovery_index(manifest, summaries, result.usage)
            replacement, recovery_payload = self._v2_recovery_replacement(
                result.replacement,
                source_items,
                run_id,
                manifest,
                visible_items=source_request.items,
            )
            # Recheck the assembled replacement before recording a state-changing event.
            assembled = self._token_estimator.estimate_items([replacement])
            if assembled > ceiling + attempts[-1]["recovery_reserve"]:
                raise _InsufficientReduction("Assembled summary cannot free the required space.")
        except _RunCancelled:
            raise
        except Exception as error:
            return await self._record(
                run_id,
                EventType.CONTEXT_COMPACTION_FAILED,
                {
                    "scope": "run",
                    "source": source,
                    "usage": result.usage.model_dump(mode="json")
                    if result and result.usage
                    else None,
                    "validation": result.validation if result else {},
                    **_summary_failure(error),
                },
            )
        replacement = replacement.model_copy(
            update={
                "role": "user",
                "context_origin": "compacted_summary",
                "context_trust": "structure_validated_untrusted",
            }
        )
        return await self._record(
            run_id,
            EventType.CONTEXT_COMPACTED,
            {
                "scope": "run",
                "strategy": "rolling_summary_v2",
                "source": source,
                "compactor": {
                    "name": result.compactor,
                    "model": result.model,
                    "prompt_version": result.prompt_version,
                },
                "summary": result.summary,
                "replacement": replacement.model_dump(mode="json"),
                **recovery_payload,
                "usage": result.usage.model_dump(mode="json") if result.usage else None,
                "validation": result.validation,
                "trust_level": result.trust_level,
                "nesting_depth": 1,
            },
        )

    async def _complete_recovery_index(
        self,
        manifest: ToolResultRecoveryManifest,
        summaries: SummaryIndex,
        compaction_usage: TokenUsage | None,
    ) -> None:
        """Populate new index rows only. Never summarize a reread as its parent result."""
        # This projection accounts for each paid call without changing the streaming
        # reducer's sequence or applying the pending compaction to the live history.
        shadow: RunState | None = None
        sources: dict[UUID, dict[str, AgentEvent]] = {}
        for entry in manifest.entries:
            if entry.description and entry.summary:
                continue
            key = (entry.source_run_id, entry.call_id)
            if key not in summaries and isinstance(self._context_compactor, LLMContextCompactor):
                if entry.capture_status == "unavailable" or entry.image_locations:
                    continue
                if entry.source_run_id not in sources:
                    events = await self._event_store.load(entry.source_run_id)
                    sources[entry.source_run_id] = {
                        e.payload["call"]["call_id"]: e
                        for e in events
                        if e.type
                        in (
                            EventType.TOOL_COMPLETED,
                            EventType.TOOL_FAILED,
                            EventType.HUMAN_INPUT_RESUMED,
                        )
                        and isinstance(e.payload.get("call"), dict)
                        and e.payload["call"].get("call_id")
                    }
                original = sources[entry.source_run_id].get(entry.call_id)
                if original is None or not original.payload.get("output"):
                    continue
                if shadow is None:
                    shadow = reduce_run(await self._state_reader.load(manifest.run_id))
                    if compaction_usage:
                        shadow.usage.total_tokens += compaction_usage.total_tokens or (
                            compaction_usage.input_tokens + compaction_usage.output_tokens
                        )
                if shadow.pending_steering:
                    continue
                source = SummarySource(
                    key,
                    entry.tool_name,
                    original.payload["call"].get("arguments") or {},
                    entry.source_status == "failed",
                    str(original.payload["output"]),
                )
                event = await self._summarize_tool_result(
                    source,
                    shadow,
                    shadow.budget or self._default_budget(),
                    summaries,
                )
                if event is not None:
                    await self._refresh_projection(manifest.run_id, shadow, [])
            digest = summaries.get(key)
            if digest:
                entry.description = digest.description
                entry.summary = digest.summary
                if entry.capture_status == "partial" or entry.stream_refs:
                    entry.summary_scope = "partial"

    def _v2_recovery_replacement(
        self,
        replacement: ModelInputItem,
        source_items: list[ModelInputItem],
        run_id: UUID,
        manifest: ToolResultRecoveryManifest | None,
        *,
        visible_items: list[ModelInputItem],
    ) -> tuple[ModelInputItem, dict[str, Any]]:
        replacement = self._v2_image_recovery_summary(replacement, source_items, run_id)
        if manifest is None:
            return replacement, {}
        # Compare with what can leave the context, before any emergency masking
        # used only to transport the summary. Stored bodies may be much larger.
        source_tokens = self._token_estimator.estimate_items(visible_items)
        available = source_tokens - self._token_estimator.estimate_items([replacement]) - 1
        replacement, diagnostics = attach_notice(
            replacement,
            manifest,
            self._token_estimator,
            min(self._options.context_recovery_index_max_tokens, available),
        )
        diagnostics["estimated_source_tokens"] = source_tokens
        diagnostics["estimated_replacement_tokens"] = self._token_estimator.estimate_items(
            [replacement]
        )
        return replacement, {
            "recovery_manifest": manifest.model_dump(mode="json"),
            "recovery": diagnostics,
        }

    async def _v2_summary_reduces_context(
        self,
        run_id: UUID,
        source_items: list[ModelInputItem],
        replacement: ModelInputItem,
        source: dict[str, Any],
        usage: TokenUsage | None,
    ) -> bool:
        if self._token_estimator.estimate_items([replacement]) < (
            self._token_estimator.estimate_items(source_items)
        ):
            return True
        await self._record(
            run_id,
            EventType.CONTEXT_COMPACTION_FAILED,
            {
                "source": source,
                "error": "Summary did not reduce context; original history retained.",
                "fallback": "capacity_error",
                "reason": "summary_insufficient_reduction",
                "usage": usage.model_dump(mode="json") if usage else None,
            },
        )
        return False

    @staticmethod
    def _v2_image_recovery_summary(
        replacement: ModelInputItem, source_items: list[ModelInputItem], run_id: UUID
    ) -> ModelInputItem:
        """Keep visual evidence locations even if the LLM summary omits them."""
        refs: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in source_items:
            locations = [*item.context_image_refs]
            for location in image_recovery_locations(item):
                locations.append(
                    {
                        "tool": item.name,
                        "result_ref": f"tool-event://{item.source_run_id or run_id}/{item.call_id}",
                        **location,
                    }
                )
            for location in locations:
                key = json.dumps(location, sort_keys=True, ensure_ascii=False)
                if key not in seen:
                    refs.append(location)
                    seen.add(key)
        if not refs:
            return replacement
        return replacement.model_copy(
            update={
                "context_image_refs": refs,
                "content": (replacement.content or "")
                + (
                    "\nVisual evidence references (pixels are NOT in this summary; "
                    "use view_image/view_pdf_page to verify details):\n"
                    + json.dumps(refs, ensure_ascii=False, separators=(",", ":"))
                ),
            }
        )

    @staticmethod
    def _v2_complete_tool_boundary(
        items: list[ModelInputItem], source_start: int, source_end: int
    ) -> int:
        """Keep every call and its result on the same side of a compaction cut.

        Parallel calls may have several calls followed by several results, so an
        adjacency check cannot establish a safe boundary.
        """

        while source_end > source_start:
            result_ids = {
                item.call_id
                for item in items[source_start:source_end]
                if item.kind == "tool_result"
            }
            incomplete = next(
                (
                    index
                    for index in range(source_start, source_end)
                    if items[index].kind == "tool_call" and items[index].call_id not in result_ids
                ),
                None,
            )
            if incomplete is None:
                break
            source_end = incomplete
        return source_end

    async def _maybe_compact(self, run_id: UUID, state: RunState) -> AgentEvent | None:
        """达到阈值时压缩当前 Run 的历史前缀, 并记录完整审计元数据。

        这是“Run 内压缩”, 只处理 ``state.items``; 它与
        ``_prior_conversation_messages`` 的“跨 Run 会话分段摘要”互不替代。压缩时保留最近
        若干项, 并且永远不把已有摘要再次交给 Compactor, 所以 nesting_depth 固定为 1。
        """

        threshold = self._options.compaction_threshold_tokens
        if self._context_compactor is None or threshold is None:
            return None
        tools = self._specs_for_state(state)
        request = self._context_builder.build(state, tools)
        before_tokens = self._token_estimator.estimate_request(request)
        if before_tokens < threshold:
            return None
        source_end = max(0, len(state.items) - self._options.compaction_keep_recent_items)
        prior_summary_indexes = [
            index
            for index, item in enumerate(state.items[:source_end])
            if item.context_origin == "compacted_summary"
        ]
        # 从最后一个已有摘要之后开始选源内容, 避免“摘要再摘要”逐轮放大误差。
        source_start = max(prior_summary_indexes, default=-1) + 1
        if (
            source_start < source_end < len(state.items)
            and state.items[source_end - 1].kind == "tool_call"
            and state.items[source_end].kind == "tool_result"
        ):
            # tool_call 与紧随其后的 tool_result 是一个语义整体。若候选结束边界正好从两者
            # 中间切开, 则把 tool_call 留在近期原文区。
            source_end -= 1
        if (
            source_start < source_end < len(state.items)
            and state.items[source_end - 1].kind == "reasoning"
            and state.items[source_end].kind in {"tool_call", "message"}
        ):
            # reasoning 必须与随后的 tool_call/assistant 消息一起回传, 不能单独截断.
            source_end -= 1
        if (
            source_start < source_end
            and source_start > 0
            and state.items[source_start - 1].kind == "tool_call"
            and state.items[source_start].kind == "tool_result"
        ):
            # 同理, 若候选开始边界落在一对工具项中间, 则跳过孤立的 tool_result。
            source_start += 1
        if (
            source_start < source_end
            and source_start > 0
            and state.items[source_start - 1].kind == "reasoning"
            and state.items[source_start].kind in {"tool_call", "message"}
        ):
            source_start -= 1
        if source_start >= source_end:
            return None
        source_items = list(state.items[source_start:source_end])
        if any(item.context_origin != "original" for item in source_items):
            raise ValueError("Compaction source cannot contain a prior summary.")
        source_fingerprint = hashlib.sha256(
            json.dumps(
                [item.model_dump(mode="json") for item in source_items],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        base_payload: dict[str, Any] = {
            "source": {
                "item_start": source_start,
                "item_end_exclusive": source_end,
                "item_count": len(source_items),
                "contains_summary": False,
                "sha256": source_fingerprint,
                "through_event_sequence": state.last_sequence,
            },
            "trigger": {
                "reason": "estimated_tokens_at_or_above_threshold",
                "threshold_tokens": threshold,
            },
            "tokens": {
                "before": before_tokens,
                "source": self._token_estimator.estimate_items(source_items),
            },
        }
        with self._observability.start_span(
            CONTEXT_SPAN,
            {
                RUN_ID: str(run_id),
                CONTEXT_SOURCE_ITEMS: len(source_items),
                CONTEXT_TOKENS_BEFORE: before_tokens,
                CONTEXT_TRUST_LEVEL: "structure_validated_untrusted",
                CONTEXT_NESTING_DEPTH: 1,
                CONTEXT_SCOPE: "run",
            },
        ) as context_span:
            try:
                result = await self._compact_with_capture(
                    run_id, self._tool_delivery_items(source_items, run_id)
                )
            except Exception as error:
                context_span.set_error(type(error).__name__)
                # 压缩失败不会丢弃原上下文。记录失败事实后回退到 full_context, 主循环仍可
                # 用未修改的 state.items 调用模型。
                return await self._record(
                    run_id,
                    EventType.CONTEXT_COMPACTION_FAILED,
                    {
                        **base_payload,
                        "error": f"{type(error).__name__}: {error}",
                        "fallback": "full_context",
                    },
                )
            replacement = result.replacement.model_copy(
                update={
                    "role": "user",
                    "context_origin": "compacted_summary",
                    "context_trust": "structure_validated_untrusted",
                }
            )
            after_items = [*state.items[:source_start], replacement, *state.items[source_end:]]
            after_request = request.model_copy(update={"items": after_items})
            base_payload["tokens"]["after"] = self._token_estimator.estimate_request(after_request)
            context_span.set_attribute(CONTEXT_TOKENS_AFTER, base_payload["tokens"]["after"])
        return await self._record(
            run_id,
            EventType.CONTEXT_COMPACTED,
            {
                **base_payload,
                "compactor": {
                    "name": result.compactor,
                    "model": result.model,
                    "prompt_version": result.prompt_version,
                },
                "summary": result.summary,
                "usage": result.usage.model_dump(mode="json") if result.usage else None,
                "replacement": replacement.model_dump(mode="json"),
                "validation": result.validation,
                "trust_level": result.trust_level,
                "nesting_depth": 1,
            },
        )

    @staticmethod
    def _model_request_snapshot(request: ModelRequest) -> dict[str, Any]:
        """保存本次实际发给 Provider 的指令、消息和工具契约, 供本地观测页还原。"""

        return {
            "instructions": request.instructions,
            "tool_choice": request.tool_choice,
            "items": [item.model_dump(mode="json", exclude_none=True) for item in request.items],
            "tools": [
                {
                    "name": spec.name,
                    "description": spec.description,
                    "input_schema": spec.input_schema,
                }
                for spec in request.tools
            ],
        }

    async def _compact_with_capture(
        self, run_id: UUID, items: list[ModelInputItem], budget: RunBudget | None = None
    ) -> Any:
        assert self._context_compactor is not None
        events = await self._state_reader.load(run_id)
        with api_capture_scope(
            store=self._api_capture,
            run_id=str(run_id),
            conversation_id=str(events[0].resolved_conversation_id),
            model_call_id=str(uuid4()),
            purpose="summary",
        ):
            if isinstance(self._context_compactor, LLMContextCompactor):
                limit = budget or self._default_budget()

                def allowed(request: ModelRequest, used: TokenUsage) -> bool:
                    cap = request.max_output_tokens or 4096
                    space = self._v2_context_budget(request, limit, cap)
                    if self._deadline_expired(limit) or not self._v2_request_fits(
                        request, space.input_budget
                    ):
                        return False
                    if limit.max_total_tokens is None and limit.max_cost_usd is None:
                        return True
                    shadow = reduce_run(events)
                    shadow.usage.total_tokens += used.total_tokens
                    shadow.estimated_cost_usd += self._usage_cost(limit.pricing, used)
                    size = self._token_estimator.estimate_request(request)
                    if (
                        limit.max_total_tokens is not None
                        and shadow.usage.total_tokens + size + cap > limit.max_total_tokens
                    ):
                        return False
                    affordable = self._affordable_output_tokens(limit, shadow, estimated_input=size)
                    return affordable is None or affordable >= cap

                return await self._context_compactor.compact(items, retry_allowed=allowed)
            return await self._context_compactor.compact(items)

    async def _record(
        self,
        run_id: UUID,
        event_type: EventType,
        payload: dict[str, Any],
        *,
        model_call_id: UUID | None = None,
        approval_id: UUID | None = None,
        artifact_id: str | None = None,
        sensitivity: SensitivityLevel | None = None,
    ) -> AgentEvent:
        """以乐观并发方式追加事件, 防止两个写者静默覆盖同一个 Run。

        进程内 lock 串行化同一 AgentLoop 的写入; ``expected_sequence`` 再处理其他进程或
        WebSocket 控制协程造成的竞争。普通冲突向上抛出, 只有两个具有明确语义的竞争会被
        特殊处理: Cancel 立即终止主循环; Steering 抢先写入后, 当前写者重读末事件并重试,
        让纠偏有机会在完成 Run 之前进入下一安全点。
        """

        if self._api_capture is not None and event_type in {
            EventType.MODEL_STARTED,
            EventType.MODEL_FAILED,
            EventType.RUN_FAILED,
            EventType.CONTEXT_COMPACTION_FAILED,
        }:
            # SDK exceptions can echo credentials in their remote error body.
            # Redact audit-only requests/diagnostics, never executable model
            # tool calls or the Runtime's active input/state.
            payload = cast(
                dict[str, Any],
                json.loads(
                    SecretFilter(self._api_capture.secrets).clean(
                        json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    )
                ),
            )
        lock = self._record_locks.setdefault(run_id, asyncio.Lock())
        async with lock:
            while True:
                latest = await self._event_store.load_latest(run_id)
                expected_sequence = latest.sequence if latest else 0
                conversation_id = latest.resolved_conversation_id if latest else run_id
                try:
                    return await self._event_store.append(
                        run_id,
                        event_type,
                        payload,
                        expected_sequence=expected_sequence,
                        conversation_id=conversation_id,
                        model_call_id=model_call_id,
                        approval_id=approval_id,
                        artifact_id=artifact_id,
                        sensitivity=sensitivity,
                    )
                except ConcurrencyError:
                    # append 失败说明读取 latest 后又有别的写者提交了事实, 必须重新读取, 不能
                    # 直接使用旧 expected_sequence 猜测新位置。
                    latest = await self._event_store.load_latest(run_id)
                    if latest and latest.type == EventType.RUN_CANCELLED:
                        raise _RunCancelled from None
                    if latest and latest.type == EventType.STEERING_REQUESTED:
                        # Steering 与模型完成事件竞争时, 允许本次事件接在 requested 后面;
                        # 随后 _refresh_projection 会将请求放入 pending_steering, Run 不会越过
                        # 用户刚提交的纠偏直接结束。
                        continue
                    raise

    async def _refresh_projection(
        self,
        run_id: UUID,
        state: RunState,
        collected_events: list[AgentEvent],
    ) -> None:
        """从当前 sequence 增量追赶内存投影。

        ``state`` 是本次循环的工作副本, ``collected_events`` 用于调用方继续向外 yield 或做
        本地判断。并发 Steering/Cancel 可能由另一协程写入, 因此每个安全点都用
        ``load_after`` 追赶; 若工作副本丢失, 仍可用完整事件调用 ``reduce_run`` 重建。
        """

        new_events = await self._state_reader.load_after(run_id, state.last_sequence)
        for event in new_events:
            apply_run_event(state, event)
        collected_events.extend(new_events)

    async def _prior_conversation_messages_v2(
        self, run_id: UUID, *, run_events: list[AgentEvent]
    ) -> _V2History:
        """从原始事件和最新仍有效的滚动摘要构造跨 Run 历史。"""

        conversation_id = run_events[0].resolved_conversation_id
        events = await self._state_reader.load_conversation(conversation_id)
        projection = reduce_conversation(events, conversation_id=conversation_id)
        run_order = [run.run_id for run in projection.runs]
        current_index = run_order.index(run_id)
        prior_run_ids = set(run_order[:current_index])
        state = reduce_run(run_events, run_id=run_id)
        selected = [
            message
            for message in projection.messages
            if message.run_id in prior_run_ids and message.run_id != state.retry_of_run_id
        ]
        grouped = _history_items_by_message(events, selected, preserve_compaction=True)
        active_ids = [message.event_id for message in selected]
        summary: ModelInputItem | None = None
        covered: list[UUID] = []
        summary_id: UUID | None = None
        for event in events:
            if event.type != EventType.CONVERSATION_CONTEXT_COMPACTED:
                continue
            if event.payload.get("strategy") != "rolling_summary_v2":
                continue
            source = event.payload.get("source")
            if not isinstance(source, dict):
                continue
            try:
                source_data = cast(dict[str, Any], source)
                raw_ids = source_data["message_event_ids"]
                if not isinstance(raw_ids, list):
                    continue
                candidate_ids = [UUID(str(value)) for value in cast(list[Any], raw_ids)]
                candidate = ModelInputItem.model_validate(event.payload["replacement"])
            except (KeyError, TypeError, ValueError):
                continue
            if (
                candidate_ids
                and active_ids[: len(candidate_ids)] == candidate_ids
                and candidate.context_origin == "compacted_summary"
                and candidate.context_trust == "structure_validated_untrusted"
                and len(candidate_ids) >= len(covered)
            ):
                summary, covered, summary_id = candidate, candidate_ids, event.id
        raw = selected[len(covered) :]
        for message in raw:
            for item in grouped.get(message.event_id, []):
                item.source_run_id = message.run_id
        items = ([summary] if summary is not None else []) + _flatten_history_items(grouped, raw)
        return _V2History(
            items,
            raw,
            {message.event_id: message for message in selected},
            grouped,
            covered,
            summary_index(
                events,
                {
                    run.run_id
                    for run in projection.runs
                    if not run.undone and run.run_id != state.retry_of_run_id
                },
            ),
            summary_id,
        )

    async def _prior_conversation_messages(
        self, run_id: UUID, *, run_events: list[AgentEvent] | None = None
    ) -> tuple[list[ModelInputItem], list[AgentEvent]]:
        """选择跨 Run 的近期原文和一级分段摘要。

        使用 ``segmented_summary_recent_raw_v1`` 策略:

        1. 重建整个会话, 选出当前 Run 之前且仍可见的用户/助手消息;
        2. Retry 时排除源 Run, 避免相同输入和回答在上下文中重复出现;
        3. 保留最近 ``conversation_history_max_messages`` 条原文, 并附带这些消息对应的
           tool_call / tool_result / reasoning, 这样追问才能回忆已执行过的工具;
        4. 更早的消息优先复用已有合法摘要, 尚未覆盖的消息按固定 segment 大小压缩;
        5. 最终返回“最近若干摘要段 + 最近原文”, 以及本次新写入的压缩审计事件。

        工具历史只进入模型上下文, 不会变成当前 Run 的待执行调用, 因此不会重放副作用,
        也不会继承上一轮审批状态。所有摘要必须引用当前仍然有效的原始 message event_id,
        并保持 ``structure_validated_untrusted``。Undo 后来源消息不再 active, 对应旧摘要
        也会失效。
        """

        resolved_run_events = run_events or await self._state_reader.load(run_id)
        if not resolved_run_events:
            raise KeyError(f"Run {run_id} was not found.")
        conversation_id = resolved_run_events[0].resolved_conversation_id
        conversation_events = await self._state_reader.load_conversation(conversation_id)
        projection = reduce_conversation(
            conversation_events,
            conversation_id=conversation_id,
        )
        run_order = [run.run_id for run in projection.runs]
        current_index = run_order.index(run_id)
        prior_run_ids = set(run_order[:current_index])
        state = reduce_run(resolved_run_events, run_id=run_id)
        selected = [
            message
            for message in projection.messages
            if message.run_id in prior_run_ids and message.run_id != state.retry_of_run_id
        ]
        # selected 已由 reduce_conversation 排除控制 Run 和 undone Run; 这里再排除 retry 源,
        # 因为当前 Retry Run 自己已复制源输入, 若同时带入源消息会重复任务。
        limit = self._options.conversation_history_max_messages
        if limit == 0:
            return [], []

        active_message_ids = {message.event_id for message in selected}
        run_order_index = {
            candidate.run_id: index for index, candidate in enumerate(projection.runs)
        }
        summary_events = sorted(
            (
                event
                for event in conversation_events
                if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
                and event.run_id in prior_run_ids
            ),
            key=lambda event: (run_order_index[event.run_id], event.sequence),
        )
        valid_summaries: list[tuple[AgentEvent, ModelInputItem]] = []
        covered_ids: set[UUID] = set()
        for event in summary_events:
            # 摘要不是“存在就信任”: 必须校验来源 ID 仍属于当前可见会话、replacement 结构
            # 合法、来源/信任标签正确且角色为 user 数据项。
            source = event.payload.get("source")
            replacement = event.payload.get("replacement")
            if not isinstance(source, dict) or not isinstance(replacement, dict):
                continue
            source = cast(dict[str, Any], source)
            replacement = cast(dict[str, Any], replacement)
            raw_ids = source.get("message_event_ids")
            if not isinstance(raw_ids, list):
                continue
            raw_ids = cast(list[Any], raw_ids)
            try:
                source_ids = {UUID(str(value)) for value in raw_ids}
                item = ModelInputItem.model_validate(replacement)
            except (TypeError, ValueError):
                continue
            if (
                source_ids
                and source_ids <= active_message_ids
                and source.get("includes_tool_history") is True
                and item.context_origin == "compacted_summary"
                and item.context_trust == "structure_validated_untrusted"
                and item.role == "user"
            ):
                valid_summaries.append((event, item))
                covered_ids.update(source_ids)

        # recent 永远保留原文; older 中已被合法摘要覆盖的消息无需重复压缩或再次发送。
        items_by_message_id = _history_items_by_message(conversation_events, selected)
        recent = selected[-limit:]
        older = selected[:-limit]
        uncovered = [message for message in older if message.event_id not in covered_ids]
        emitted: list[AgentEvent] = []
        segment_size = self._options.conversation_summary_segment_messages
        if (
            self._context_compactor is not None
            and self._options.conversation_summary_max_segments > 0
            and len(uncovered) >= segment_size
        ):
            # 每次进入只压缩最早一个完整 segment。新摘要先写事件; 下一轮/下次 Follow-up 会
            # 复用它并继续处理后面的未覆盖 segment, 避免一次调用产生无界数量的摘要请求。
            segment = uncovered[:segment_size]
            source_items = _flatten_history_items(items_by_message_id, segment)
            fingerprint = hashlib.sha256(
                json.dumps(
                    [
                        {
                            "event_id": str(message.event_id),
                            "role": message.role,
                            "content": message.content,
                        }
                        for message in segment
                    ],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            input_fingerprint = hashlib.sha256(
                json.dumps(
                    [item.model_dump(mode="json", exclude_none=True) for item in source_items],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            source_payload: dict[str, Any] = {
                "message_event_ids": [str(message.event_id) for message in segment],
                "message_count": len(segment),
                "contains_summary": False,
                "includes_tool_history": True,
                "sha256": fingerprint,
                "compactor_input_sha256": input_fingerprint,
                "through_event_id": str(segment[-1].event_id),
            }
            before_tokens = self._token_estimator.estimate_items(source_items)
            with self._observability.start_span(
                CONTEXT_SPAN,
                {
                    RUN_ID: str(run_id),
                    CONTEXT_SOURCE_ITEMS: len(source_items),
                    CONTEXT_TOKENS_BEFORE: before_tokens,
                    CONTEXT_TRUST_LEVEL: "structure_validated_untrusted",
                    CONTEXT_NESTING_DEPTH: 1,
                    CONTEXT_SCOPE: "conversation",
                },
            ) as context_span:
                try:
                    result = await self._compact_with_capture(
                        run_id, self._tool_delivery_items(source_items, run_id)
                    )
                except Exception as error:
                    context_span.set_error(type(error).__name__)
                    # 会话级压缩失败时只保留有界的近期原文, 防止因摘要服务故障把无限历史
                    # 重新塞回请求; 失败原因和回退策略都会成为审计事件。
                    emitted.append(
                        await self._record(
                            run_id,
                            EventType.CONTEXT_COMPACTION_FAILED,
                            {
                                "scope": "conversation",
                                "source": source_payload,
                                "error": f"{type(error).__name__}: {error}",
                                "fallback": "bounded_recent_raw_context",
                            },
                        )
                    )
                else:
                    replacement = result.replacement.model_copy(
                        update={
                            "role": "user",
                            "context_origin": "compacted_summary",
                            "context_trust": "structure_validated_untrusted",
                        }
                    )
                    context_span.set_attribute(
                        CONTEXT_TOKENS_AFTER,
                        self._token_estimator.estimate_items([replacement]),
                    )
                    compacted = await self._record(
                        run_id,
                        EventType.CONVERSATION_CONTEXT_COMPACTED,
                        {
                            "scope": "conversation",
                            "source": source_payload,
                            "compactor": {
                                "name": result.compactor,
                                "model": result.model,
                                "prompt_version": result.prompt_version,
                            },
                            "summary": result.summary,
                            "usage": result.usage.model_dump(mode="json") if result.usage else None,
                            "replacement": replacement.model_dump(mode="json"),
                            "validation": result.validation,
                            "trust_level": result.trust_level,
                            "nesting_depth": 1,
                        },
                    )
                    emitted.append(compacted)
                    valid_summaries.append((compacted, replacement))
                    covered_ids.update(message.event_id for message in segment)

        summary_limit = self._options.conversation_summary_max_segments
        # 摘要和原文分别限制数量: 摘要保留长期事实, recent 保留最近对话细节。两者合并后
        # 还会在主循环中接受一次 Token 阈值裁剪。
        summary_items = (
            [item for _, item in valid_summaries[-summary_limit:]] if summary_limit else []
        )
        raw_items = _flatten_history_items(items_by_message_id, recent)
        return [*summary_items, *raw_items], emitted


def _history_items_by_message(
    events: list[AgentEvent],
    selected: list[ConversationMessage],
    *,
    preserve_compaction: bool = False,
) -> dict[UUID, list[ModelInputItem]]:
    """Group prior Run views; V2 retains committed Run-local summaries and pointers."""

    items_by_message_id: dict[UUID, list[ModelInputItem]] = {}
    messages_by_run: dict[UUID, list[ConversationMessage]] = {}
    for message in selected:
        messages_by_run.setdefault(message.run_id, []).append(message)
    events_by_run: dict[UUID, list[AgentEvent]] = {}
    for event in events:
        events_by_run.setdefault(event.run_id, []).append(event)
    for run_id, run_messages in messages_by_run.items():
        run_events = events_by_run.get(run_id, [])
        grouped = _group_items_by_conversation_messages(
            (
                reduce_run(run_events, run_id=run_id).items
                if preserve_compaction
                else _original_history_items_for_run(run_events, run_id)
            ),
            run_messages,
            preserve_compaction=preserve_compaction,
        )
        for message, items in grouped:
            items_by_message_id[message.event_id] = items
    return items_by_message_id


def _flatten_history_items(
    items_by_message_id: dict[UUID, list[ModelInputItem]],
    messages: list[ConversationMessage],
) -> list[ModelInputItem]:
    """按消息顺序展开分组后的历史项, 缺失分组时回退到纯文本消息."""

    items: list[ModelInputItem] = []
    for message in messages:
        group = items_by_message_id.get(message.event_id)
        if group is not None:
            items.extend(item.model_copy(deep=True) for item in group)
        else:
            items.append(ModelInputItem.message(message.role, message.content))
    return items


def _original_history_items_for_run(events: list[AgentEvent], run_id: UUID) -> list[ModelInputItem]:
    """Legacy V1 replay only; V2 must retain Run-local compaction replacements."""

    ordered = sorted(events, key=lambda event: event.sequence)
    if not ordered:
        return []
    state = RunState(run_id=run_id, conversation_id=ordered[0].resolved_conversation_id)
    for event in ordered:
        if event.type == EventType.CONTEXT_COMPACTED:
            if event.run_id != state.run_id:
                raise ValueError(f"Event {event.id} does not belong to run {state.run_id}.")
            if event.sequence != state.last_sequence + 1:
                raise ValueError(
                    f"Projection expected sequence {state.last_sequence + 1}, got {event.sequence}."
                )
            state.last_sequence = event.sequence
            continue
        apply_run_event(state, event)
    return state.items


def _group_items_by_conversation_messages(
    items: list[ModelInputItem],
    messages: list[ConversationMessage],
    *,
    preserve_compaction: bool = False,
) -> list[tuple[ConversationMessage, list[ModelInputItem]]]:
    """把 user 消息单独成组, 把 reasoning/tool_call/tool_result 归到随后的助手消息."""

    groups: list[tuple[ConversationMessage, list[ModelInputItem]]] = []
    compacted = preserve_compaction and any(
        item.context_origin == "compacted_summary" for item in items
    )
    cursor = 0
    for message in messages:
        group: list[ModelInputItem] = []
        matched = False
        while cursor < len(items):
            item = items[cursor]
            if (
                item.kind == "message"
                and item.phase != "commentary"
                and item.context_origin != "compacted_summary"
                and item.role == message.role
                and item.content == message.content
                and not matched
            ):
                group.append(item)
                cursor += 1
                matched = True
                if message.role == "user":
                    break
                continue
            if (
                item.kind == "message"
                and item.phase != "commentary"
                and item.context_origin != "compacted_summary"
            ):
                break
            if matched and message.role == "user":
                break
            group.append(item)
            cursor += 1
        if not matched:
            # Missing messages were consumed by this Run's summary. Preserve its
            # items (including the recovery pointer), never reconstruct their bodies.
            groups.append(
                (
                    message,
                    group if compacted else [ModelInputItem.message(message.role, message.content)],
                )
            )
            continue
        groups.append((message, group))
    if groups and cursor < len(items):
        groups[-1][1].extend(items[cursor:])
    return groups


def _drop_oldest_prior_history_prefix(items: list[ModelInputItem]) -> list[ModelInputItem]:
    """丢掉最旧一段先前历史, 且不把 tool_call/tool_result 或 reasoning 从所属消息上切开."""

    if not items:
        return items
    if items[0].kind == "message" and items[0].role == "user":
        return items[1:]
    index = 0
    while index < len(items):
        item = items[index]
        index += 1
        if item.kind == "message" and item.phase != "commentary":
            break
    return items[index:]
