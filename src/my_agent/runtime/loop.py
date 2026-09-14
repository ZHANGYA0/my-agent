"""Agent 的核心执行循环.

建议把这个文件作为源码阅读的第一站. 它只负责推进一次 run, 不负责 HTTP、数据库 SQL、
厂商请求格式或工具的具体业务逻辑. 所有外部能力都通过 Protocol 注入.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from my_agent.context.protocol import ContextBuilder, ContextCompactor, TokenEstimator
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.domain.models import (
    ApprovalDecision,
    ApprovalScope,
    ConversationItem,
    ModelCapabilities,
    ModelPricing,
    ModelRequest,
    ModelStreamEvent,
    RiskLevel,
    RunBudget,
    RunState,
    RunStatus,
    SessionAuthorization,
    TokenUsage,
    ToolCall,
    ToolSpec,
)
from my_agent.models.errors import ModelProviderError
from my_agent.models.protocol import (
    CapabilityAwareModelProvider,
    ModelProvider,
    StreamingModelProvider,
)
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
from my_agent.runtime.reducer import (
    apply_run_event,
    reduce_conversation,
    reduce_events,
    unresolved_tool_calls,
)
from my_agent.storage.protocol import ConcurrencyError, EventStore
from my_agent.tools.executor import (
    DefaultToolExecutor,
    ToolArgumentsError,
    ToolExecutionError,
    ToolExecutionOutcome,
)
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress
from my_agent.tools.registry import ToolRegistry


class _RunCancelled(Exception):
    """内部控制流: 另一个写者已把 Run 置为 cancelled。"""


@dataclass(slots=True)
class _PreparedToolCall:
    call: ToolCall
    events: list[AgentEvent]
    ready: bool
    paused: bool = False


@dataclass(frozen=True, slots=True)
class RunOptions:
    """单次运行的确定性边界, 防止 Agent 无限制执行."""

    workspace: Path
    max_turns: int = 12
    max_total_tokens: int | None = None
    max_output_tokens_per_call: int | None = None
    max_wall_time_seconds: float | None = None
    max_cost_usd: Decimal | None = None
    pricing: ModelPricing | None = None
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    task_difficulty: Literal["simple", "standard", "complex"] | None = None
    require_prompt_caching: bool = False
    max_repeated_tool_calls: int = 3
    compaction_threshold_tokens: int | None = 8_000
    compaction_keep_recent_items: int = 4
    conversation_history_max_messages: int = 20
    conversation_summary_segment_messages: int = 20
    conversation_summary_max_segments: int = 20

    def __post_init__(self) -> None:
        if self.max_turns < 1:
            raise ValueError("max_turns must be at least 1.")
        if self.max_total_tokens is not None and self.max_total_tokens < 1:
            raise ValueError("max_total_tokens must be at least 1 when configured.")
        if self.max_output_tokens_per_call is not None and self.max_output_tokens_per_call < 1:
            raise ValueError("max_output_tokens_per_call must be at least 1 when configured.")
        if self.conversation_history_max_messages < 0:
            raise ValueError("conversation_history_max_messages cannot be negative.")
        if self.conversation_summary_segment_messages < 1:
            raise ValueError("conversation_summary_segment_messages must be at least 1.")
        if self.conversation_summary_max_segments < 0:
            raise ValueError("conversation_summary_max_segments cannot be negative.")
        RunBudget(
            max_turns=self.max_turns,
            max_total_tokens=self.max_total_tokens,
            max_output_tokens_per_call=self.max_output_tokens_per_call,
            max_wall_time_seconds=self.max_wall_time_seconds,
            max_cost_usd=self.max_cost_usd,
            pricing=self.pricing,
            reasoning_effort=self.reasoning_effort,
            task_difficulty=self.task_difficulty,
            require_prompt_caching=self.require_prompt_caching,
            max_repeated_tool_calls=self.max_repeated_tool_calls,
        )


class AgentLoop:
    """基于 append-only event stream 的透明模型/工具循环.

    核心规则只有三个:

    1. 每一个状态变化必须先记录成事件.
    2. 当前状态不单独维护, 而是由历史事件通过 reducer 重建.
    3. 模型只能给出最终答案或提出工具调用, 是否执行工具由 PolicyEngine 决定.

    `start` 和 `resume` 都返回异步事件流, 因此 CLI、HTTP 和未来前端可以复用同一运行语义.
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
        token_estimator: TokenEstimator | None = None,
        observability: Observability | None = None,
        now: Callable[[], datetime] | None = None,
        action_previewer: ActionPreviewBuilder | None = None,
    ) -> None:
        self._provider = provider
        self._context_builder = context_builder
        self._registry = registry
        self._executor = executor
        self._policy = policy
        self._event_store = event_store
        self._options = options
        self._context_compactor = context_compactor
        self._token_estimator = token_estimator or HeuristicTokenEstimator()
        self._observability = observability or NoopObservability()
        self._now = now or (lambda: datetime.now(UTC))
        self._action_previewer = action_previewer or ActionPreviewBuilder()
        self._cancel_requests: dict[UUID, asyncio.Event] = {}
        self._record_locks: dict[UUID, asyncio.Lock] = {}

    @property
    def model_capabilities(self) -> ModelCapabilities:
        """返回当前 adapter 的保守能力声明。"""

        if isinstance(self._provider, CapabilityAwareModelProvider):
            return self._provider.capabilities
        return ModelCapabilities(streaming=isinstance(self._provider, StreamingModelProvider))

    @property
    def tool_specs(self) -> list[ToolSpec]:
        """返回组合根实际注册的公开 Tool Contract 快照。"""

        return self._registry.specs()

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
            "retry": spec.retry.model_dump(mode="json"),
            "max_result_bytes": spec.max_result_bytes,
            "output_schema_sha256": output_schema_hash,
        }

    def _default_budget(self) -> RunBudget:
        return RunBudget(
            max_turns=self._options.max_turns,
            max_total_tokens=self._options.max_total_tokens,
            max_output_tokens_per_call=self._options.max_output_tokens_per_call,
            max_wall_time_seconds=self._options.max_wall_time_seconds,
            max_cost_usd=self._options.max_cost_usd,
            pricing=self._options.pricing,
            reasoning_effort=self._options.reasoning_effort,
            task_difficulty=self._options.task_difficulty,
            require_prompt_caching=self._options.require_prompt_caching,
            max_repeated_tool_calls=self._options.max_repeated_tool_calls,
        )

    def _materialize_budget(self, budget: RunBudget) -> RunBudget:
        deadline = None
        if budget.max_wall_time_seconds is not None:
            deadline = self._now() + timedelta(seconds=budget.max_wall_time_seconds)
        return budget.model_copy(update={"deadline_at": deadline})

    @staticmethod
    def _budget_snapshot(budget: RunBudget) -> dict[str, Any]:
        return budget.model_dump(mode="json")

    async def start(
        self,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
        run_id: UUID | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """创建一个新 run, 写入首条事件后持续推进到终态或暂停态."""

        current_run_id = run_id or uuid4()
        # 调用方可以指定 run_id 以便关联外部任务, 但绝不允许覆盖已有事件流.
        if await self._event_store.load_latest(current_run_id):
            raise ValueError(f"Run {current_run_id} already exists.")

        # run.started 保存恢复所需的最小输入. 进程退出后不依赖内存对象也能重建.
        yield await self._event_store.append(
            current_run_id,
            EventType.RUN_STARTED,
            {
                "input": user_input,
                "model": model,
                "instructions": instructions,
                "provider": self._provider.name,
                "model_capabilities": self._capability_snapshot(),
                "budget": self._budget_snapshot(
                    self._materialize_budget(budget or self._default_budget())
                ),
            },
            expected_sequence=0,
            conversation_id=current_run_id,
        )
        async for event in self._continue(current_run_id, operation="start"):
            yield event

    async def resume(
        self,
        run_id: UUID,
        decision: ApprovalDecision,
        *,
        action_digest: str | None = None,
        scope: ApprovalScope = ApprovalScope.ONCE,
    ) -> AsyncIterator[AgentEvent]:
        """处理人工审批, 然后从持久化事件继续原来的 run.

        批准时执行此前挂起的工具. 拒绝时把拒绝原因作为 tool_result 回填给模型,
        让模型有机会改用低风险方案, 而不是直接把整个 run 判为失败.
        """

        state = reduce_events(await self._event_store.load(run_id), run_id=run_id)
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
            for event in reversed(await self._event_store.load(run_id))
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
            current_preview = self._action_previewer.build(spec, call, self._options.workspace)
            if current_preview.action_digest != expected_digest:
                raise ValueError(
                    "The action changed after preview; request a new approval preview."
                )
            if (
                scope == ApprovalScope.CONVERSATION
                and spec.risk_level != RiskLevel.R1_WORKSPACE_WRITE
            ):
                raise ValueError("Conversation authorization is limited to R1 workspace writes.")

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
                {"call": call.model_dump(mode="json"), "reason": "Denied by user."},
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
                preview = self._action_previewer.build(spec, call, self._options.workspace)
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
            if scope == ApprovalScope.CONVERSATION:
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
            async for event in self._execute_call(run_id, call):
                yield event

        # 无论批准还是拒绝, 后续都重新进入同一个循环, 不复制另一套恢复逻辑.
        async for event in self._continue(run_id, operation="resume"):
            yield event

    async def recover(self, run_id: UUID) -> AsyncIterator[AgentEvent]:
        """继续一个因进程退出而停在 running 状态的持久化 run."""

        events = await self._event_store.load(run_id)
        if not events:
            raise KeyError(f"Run {run_id} was not found.")
        state = reduce_events(events, run_id=run_id)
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
        async for event in self._continue(run_id, operation="recover"):
            yield event

    async def cancel(self, run_id: UUID) -> AgentEvent:
        """持久化用户取消; 重复取消返回同一事实, 不创建第二个终态."""

        while True:
            events = await self._event_store.load(run_id)
            if not events:
                self._cancel_requests.pop(run_id, None)
                raise KeyError(f"Run {run_id} was not found.")
            state = reduce_events(events, run_id=run_id)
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
        """持久化用户纠偏, 并由执行循环在下一安全点应用。"""

        if not user_input.strip():
            raise ValueError("Steering input cannot be empty.")
        with self._observability.start_span(
            STEERING_SPAN,
            {RUN_ID: str(run_id), OPERATION: "steer"},
        ) as steering_span:
            while True:
                events = await self._event_store.load(run_id)
                if not events:
                    raise KeyError(f"Run {run_id} was not found.")
                state = reduce_events(events, run_id=run_id)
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
    ) -> AsyncIterator[AgentEvent]:
        """以相同输入和配置创建新的子 Run, 不改写或复用源 Run。"""

        source_events = await self._event_store.load(run_id)
        if not source_events:
            raise KeyError(f"Run {run_id} was not found.")
        source = reduce_events(source_events, run_id=run_id)
        if source.status not in {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            raise ValueError(f"Run {run_id} cannot be retried from {source.status.value}.")
        if source.operation == "undo":
            raise ValueError("Undo control runs cannot be retried.")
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
            await self._event_store.load_conversation(conversation_id),
            conversation_id=conversation_id,
        )
        if conversation.latest_run.run_id != run_id:
            raise ValueError("Only the latest conversation run can be retried.")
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
        async for event in self._continue(current_run_id, operation="retry"):
            yield event

    async def undo(
        self, conversation_id: UUID, *, new_run_id: UUID | None = None
    ) -> AsyncIterator[AgentEvent]:
        """追加上下文撤销控制 Run; 不删除历史, 也不声称回滚外部副作用。"""

        conversation_events = await self._event_store.load_conversation(conversation_id)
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
                if run.operation != "undo" and not run.undone
            ),
            None,
        )
        if target is None:
            raise ValueError("Conversation has no remaining run to undo.")
        target_events = await self._event_store.load(target.run_id)
        self._reject_control_after_tool_execution(target_events, operation="undo")
        target_state = reduce_events(target_events, run_id=target.run_id)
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

    async def revoke_authorization(
        self,
        conversation_id: UUID,
        grant_event_id: UUID,
        *,
        new_run_id: UUID | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """追加会话授权撤销控制 Run; 授权历史仍可完整审计。"""

        conversation_events = await self._event_store.load_conversation(conversation_id)
        if not conversation_events:
            raise KeyError(f"Conversation {conversation_id} was not found.")
        projection = reduce_conversation(conversation_events, conversation_id=conversation_id)
        latest = projection.latest_run
        if latest.status not in {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            raise ValueError("Authorization cannot be revoked while the conversation is active.")
        grants = {
            event.id
            for event in conversation_events
            if event.type == EventType.AUTHORIZATION_GRANTED
        }
        revoked = {
            UUID(str(event.payload["grant_event_id"]))
            for event in conversation_events
            if event.type == EventType.AUTHORIZATION_REVOKED
        }
        if grant_event_id not in grants or grant_event_id in revoked:
            raise ValueError("The conversation authorization is not active.")
        latest_state = reduce_events(
            await self._event_store.load(latest.run_id), run_id=latest.run_id
        )
        current_run_id = new_run_id or uuid4()
        started = await self._event_store.append(
            current_run_id,
            EventType.RUN_STARTED,
            {
                "input": "",
                "model": latest_state.model,
                "instructions": latest_state.instructions,
                "provider": self._provider.name,
                "operation": "authorization_revoke",
            },
            expected_sequence=0,
            conversation_id=conversation_id,
            parent_run_id=latest.run_id,
        )
        revoked_event = await self._event_store.append(
            current_run_id,
            EventType.AUTHORIZATION_REVOKED,
            {"grant_event_id": str(grant_event_id), "source": "user"},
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
        yield revoked_event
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
    ) -> AsyncIterator[AgentEvent]:
        """在已停止的 Conversation 尾部追加一条用户消息并启动独立 Run。"""

        conversation_events = await self._event_store.load_conversation(conversation_id)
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

        current_run_id = run_id or uuid4()
        if await self._event_store.load_latest(current_run_id):
            raise ValueError(f"Run {current_run_id} already exists.")
        yield await self._event_store.append(
            current_run_id,
            EventType.RUN_STARTED,
            {
                "input": user_input,
                "model": model,
                "instructions": instructions,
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
        async for event in self._continue(current_run_id, operation="follow_up"):
            yield event

    async def _continue(self, run_id: UUID, *, operation: str) -> AsyncIterator[AgentEvent]:
        """在最小 run Span 内推进状态机, 并保持 Telemetry 不参与状态判断."""

        initial_events = await self._event_store.load(run_id)
        if not initial_events:
            raise KeyError(f"Run {run_id} was not found.")
        conversation_id = initial_events[0].resolved_conversation_id
        latest_approval_id = next(
            (event.approval_id for event in reversed(initial_events) if event.approval_id),
            None,
        )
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
            retry_source = initial_events[0].payload.get("retry_of_run_id")
            if retry_source is not None:
                run_span.set_attribute(RETRY_SOURCE_RUN_ID, str(retry_source))
            capabilities = reduce_events(initial_events, run_id=run_id).model_capabilities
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
            try:
                async for event in self._continue_unobserved(run_id, initial_events=initial_events):
                    if event.type == EventType.STEERING_APPLIED:
                        steering_applied_count += int(event.payload.get("count", 0))
                    elif event.type == EventType.RUN_BUDGET_EXHAUSTED:
                        run_span.set_attribute(BUDGET_DIMENSION, str(event.payload["dimension"]))
                        run_span.set_attribute(BUDGET_LIMIT, float(event.payload["limit"]))
                        run_span.set_attribute(BUDGET_OBSERVED, float(event.payload["observed"]))
                    yield event
            except _RunCancelled:
                pass
            except Exception as error:
                run_span.set_error(type(error).__name__)
                raise
            final_state = reduce_events(initial_events, run_id=run_id)
            for event in await self._event_store.load_after(run_id, final_state.last_sequence):
                apply_run_event(final_state, event)
            run_span.set_attribute(RUN_STATUS, final_state.status.value)
            run_span.set_attribute(STEERING_APPLIED_COUNT, steering_applied_count)
            if final_state.status in {
                RunStatus.COMPLETED,
                RunStatus.FAILED,
                RunStatus.CANCELLED,
            }:
                self._cancel_requests.pop(run_id, None)

    async def _continue_unobserved(
        self, run_id: UUID, *, initial_events: list[AgentEvent]
    ) -> AsyncIterator[AgentEvent]:
        """推进状态机, 直到完成、失败或需要人工批准.

        首次从完整事件重建, 随后只读取游标后的新事实并增量应用。投影随时可丢弃并
        从 AgentEvent 重建, 不成为第二事实源。
        """

        run_events = list(initial_events)
        state = reduce_events(run_events, run_id=run_id)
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
            }:
                return

            # 模型已经提出但还没有 tool_result 的调用必须优先处理. 这也让进程在
            # model.completed 后崩溃时, 重启后可以从未完成工具处继续.
            unresolved = unresolved_tool_calls(state)
            budget = state.budget or self._default_budget()
            deadline_expired = self._deadline_expired(budget)
            if state.pending_steering and not unresolved:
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
                if not tool_active and repeated is not None:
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
                async for event, event_paused in self._handle_calls(run_id, calls):
                    yield event
                    paused = paused or event_paused
                if paused:
                    return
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
            if state.turns >= budget.max_turns:
                for event in await self._budget_exhausted(
                    run_id,
                    dimension="turns",
                    limit=budget.max_turns,
                    observed=state.turns,
                ):
                    yield event
                return

            # 压缩发生在模型轮次开始前, 不消耗 turn; 成功事件由 reducer 替换对应历史范围.
            compaction_event = await self._maybe_compact(run_id, state)
            if compaction_event is not None:
                yield compaction_event
                await self._refresh_projection(run_id, state, run_events)

            # ContextBuilder 决定模型能看到哪些历史, AgentLoop 不直接拼厂商消息格式.
            selected_prior_messages = list(prior_messages)
            context_state = state.model_copy(
                update={"items": [*selected_prior_messages, *state.items]}
            )
            request = self._context_builder.build(context_state, self._registry.specs())
            threshold = self._options.compaction_threshold_tokens
            while (
                selected_prior_messages
                and threshold is not None
                and self._token_estimator.estimate_request(request) >= threshold
            ):
                selected_prior_messages.pop(0)
                context_state = state.model_copy(
                    update={"items": [*selected_prior_messages, *state.items]}
                )
                request = self._context_builder.build(context_state, self._registry.specs())
            if budget.reasoning_effort is not None:
                request = request.model_copy(update={"reasoning_effort": budget.reasoning_effort})
            output_cap = request.max_output_tokens
            if budget.max_output_tokens_per_call is not None:
                output_cap = min(
                    output_cap or budget.max_output_tokens_per_call,
                    budget.max_output_tokens_per_call,
                )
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
            difficulty_input = self._token_estimator.estimate_request(
                request.model_copy(update={"tools": []})
            )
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

            # 先记录 turn/model started, 再真正请求模型. 即使请求超时也能知道失败位置.
            turn_id = uuid4()
            window_payload: dict[str, Any] = {
                "turn": state.turns + 1,
                "turn_id": str(turn_id),
                "strategy": "segmented_summary_recent_raw_v1",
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
                    "reasoning_effort": request.reasoning_effort,
                    "item_count": len(request.items),
                    "conversation_history": {
                        "strategy": "segmented_summary_recent_raw_v1",
                        "message_count": len(selected_prior_messages),
                        "max_messages": self._options.conversation_history_max_messages,
                    },
                },
                model_call_id=model_call_id,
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
                try:
                    response = None
                    fallback_count = 0
                    active_pricing = budget.pricing
                    model_stream = self._stream_model(request)
                    async with asyncio.timeout(self._remaining_wall_time(budget)):
                        async with aclosing(model_stream) as stream:
                            while True:
                                cancelled, stream_event = await self._next_model_stream_event(
                                    run_id, stream
                                )
                                if cancelled:
                                    return
                                if stream_event is None:
                                    break
                                if stream_event.type in {"route_selected", "route_fallback"}:
                                    signal = stream_event.route_signal
                                    if signal is None:
                                        raise ValueError("Routing stream event omitted evidence.")
                                    route = signal.route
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
                                elif stream_event.type == "text_delta":
                                    delta = stream_event.delta or ""
                                    if delta:
                                        yield await self._record(
                                            run_id,
                                            EventType.MESSAGE_DELTA,
                                            {"delta": delta, "turn_id": str(turn_id)},
                                        )
                                else:
                                    response = stream_event.response
                except _RunCancelled:
                    return
                except TimeoutError:
                    model_span.set_error("WallTimeBudgetExceeded")
                    yield await self._record(
                        run_id,
                        EventType.MODEL_FAILED,
                        {
                            "error": "Model generation exceeded the persisted wall-time deadline.",
                            "category": "budget_exhausted",
                            "retryable": False,
                        },
                        model_call_id=model_call_id,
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
                    model_span.set_error(type(error).__name__)
                    # Provider 异常被规范化成领域事件, 避免 SDK 异常类型泄漏到 API 层.
                    message = f"{type(error).__name__}: {error}"
                    payload: dict[str, Any] = {"error": message}
                    if isinstance(error, ModelProviderError):
                        payload.update(
                            {
                                "category": error.kind.value,
                                "retryable": error.retryable,
                                "attempts": error.attempts,
                            }
                        )
                    yield await self._record(
                        run_id,
                        EventType.MODEL_FAILED,
                        payload,
                        model_call_id=model_call_id,
                    )
                    yield await self._record(run_id, EventType.RUN_FAILED, {"error": message})
                    return
                if response is None:
                    message = "Model stream ended without a completed response."
                    model_span.set_error("IncompleteModelStreamError")
                    yield await self._record(
                        run_id,
                        EventType.MODEL_FAILED,
                        {"error": message, "category": "incomplete_stream", "retryable": True},
                        model_call_id=model_call_id,
                    )
                    yield await self._record(run_id, EventType.RUN_FAILED, {"error": message})
                    return
                model_span.set_attribute(INPUT_TOKENS, response.usage.input_tokens)
                model_span.set_attribute(OUTPUT_TOKENS, response.usage.output_tokens)
                response_cost = self._usage_cost(active_pricing, response.usage)
                if active_pricing is not None:
                    model_span.set_attribute(ESTIMATED_COST_USD, float(response_cost))

            # 保存归一化响应和 usage, 不保存不可序列化的厂商 SDK 对象.
            yield await self._record(
                run_id,
                EventType.MODEL_COMPLETED,
                {
                    "response_id": response.response_id,
                    "final_text": response.final_text,
                    "tool_calls": [call.model_dump(mode="json") for call in response.tool_calls],
                    "usage": response.usage.model_dump(mode="json"),
                    "estimated_cost_usd": str(response_cost),
                    "provider_metadata": response.provider_metadata,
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

            if response.tool_calls:
                # 工具不会在这个分支立即执行. 下一次 while 先从事件中找 unresolved call,
                # 再统一经过注册表、权限策略和执行器.
                yield await self._record(
                    run_id,
                    EventType.TURN_COMPLETED,
                    {"turn": state.turns, "outcome": "tool_calls"},
                )
                continue

            if response.final_text:
                # 只有没有工具调用时 final_text 才结束 run, 防止漏掉待执行工具.
                yield await self._record(
                    run_id,
                    EventType.MESSAGE_COMPLETED,
                    {"role": "assistant", "content": response.final_text},
                )
                yield await self._record(
                    run_id,
                    EventType.TURN_COMPLETED,
                    {"turn": state.turns, "outcome": "final_answer"},
                )
                completed = await self._complete_if_no_pending_steering(
                    run_id,
                    response.final_text,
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
    ) -> AsyncIterator[AgentEvent]:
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
        if response.final_text:
            yield ModelStreamEvent.text_delta(response.final_text)
        yield ModelStreamEvent.completed(response)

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
                {"output": output},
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

    async def _handle_call(
        self, run_id: UUID, call: ToolCall
    ) -> AsyncIterator[tuple[AgentEvent, bool]]:
        """解析调用并逐条返回事件; bool 只在审批暂停事件上为 true.

        此方法只做工具存在性和权限判断. 真正执行统一委托给 `_execute_call`.
        """

        prior_events = await self._event_store.load(run_id)
        if any(
            event.type == EventType.TOOL_STARTED
            and event.payload.get("call", {}).get("call_id") == call.call_id
            for event in prior_events
        ):
            async for event in self._execute_call(run_id, call):
                yield event, False
            return

        prepared = await self._prepare_call(run_id, call)
        for event in prepared.events:
            yield event, event.type == EventType.RUN_PAUSED
        if not prepared.ready:
            return
        async for event in self._execute_call(run_id, call):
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

        context = ToolExecutionContext(
            run_id=run_id,
            workspace=self._options.workspace,
            session_authorizations=await self._session_authorizations(run_id),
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
            preview = self._action_previewer.build(spec, call, self._options.workspace)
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

    async def _session_authorizations(self, run_id: UUID) -> list[SessionAuthorization]:
        run_events = await self._event_store.load(run_id)
        if not run_events:
            return []
        conversation_events = await self._event_store.load_conversation(
            run_events[0].resolved_conversation_id
        )
        active: dict[UUID, SessionAuthorization] = {}
        for event in conversation_events:
            if event.type == EventType.AUTHORIZATION_GRANTED:
                active[event.id] = SessionAuthorization(
                    grant_event_id=event.id,
                    tool_name=str(event.payload["tool_name"]),
                    tool_version=str(event.payload["tool_version"]),
                    risk_level=RiskLevel(str(event.payload["risk_level"])),
                    resource_scopes=sorted(
                        str(value) for value in event.payload.get("resource_scopes", [])
                    ),
                )
            elif event.type == EventType.AUTHORIZATION_REVOKED:
                active.pop(UUID(str(event.payload["grant_event_id"])), None)
        return list(active.values())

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
    ) -> AsyncIterator[tuple[AgentEvent, bool]]:
        if len(calls) == 1:
            async for item in self._handle_call(run_id, calls[0]):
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
            async for event in self._execute_call(run_id, ready[0]):
                yield event, False
            return
        if not ready:
            return

        queue: asyncio.Queue[AgentEvent | Exception | None] = asyncio.Queue()

        async def execute(call: ToolCall) -> None:
            try:
                async for event in self._execute_call(run_id, call):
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

    async def _execute_call(self, run_id: UUID, call: ToolCall) -> AsyncIterator[AgentEvent]:
        """执行已经获准的工具, 并把成功或失败统一转换成领域事件."""

        spec = self._registry.get(call.name).spec
        prior_events = await self._event_store.load(run_id)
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
        yield await self._record(
            run_id,
            EventType.TOOL_STARTED,
            {
                "call": call.model_dump(mode="json"),
                "idempotency_key": idempotency_key,
                "recovery": recovery,
                "contract": current_contract,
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
            workspace=self._options.workspace,
            idempotency_key=idempotency_key,
            is_recovery=recovery,
            progress_reporter=report_progress,
        )

        async def execute() -> ToolExecutionOutcome:
            try:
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
            execution = asyncio.create_task(execute())
            try:
                while (progress_event := await progress_queue.get()) is not None:
                    yield progress_event
                outcome = await execution
                output = outcome.output
            except ToolExecutionError as error:
                tool_span.set_error(type(error).__name__)
                # 工具失败不会在这里抛穿 Runtime. 失败结果会在下一轮交给模型处理.
                yield await self._record(
                    run_id,
                    EventType.TOOL_FAILED,
                    {
                        "call": call.model_dump(mode="json"),
                        "output": str(error),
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
                        },
                        artifact_id=artifact.artifact_id,
                    )
                yield await self._record(
                    run_id,
                    EventType.TOOL_COMPLETED,
                    {
                        "call": call.model_dump(mode="json"),
                        "output": output,
                        "idempotency_key": idempotency_key,
                        "recovery": recovery,
                        "contract": self._tool_contract_snapshot(spec),
                        "artifact_ids": [artifact.artifact_id for artifact in outcome.artifacts],
                        "artifact_capture_error_types": outcome.artifact_capture_error_types,
                    },
                )
            finally:
                if not execution.done():
                    execution.cancel()
                    with suppress(asyncio.CancelledError):
                        await execution

    async def _maybe_compact(self, run_id: UUID, state: RunState) -> AgentEvent | None:
        """达到配置阈值时压缩历史前缀, 并记录完整审计元数据."""

        threshold = self._options.compaction_threshold_tokens
        if self._context_compactor is None or threshold is None:
            return None
        tools = self._registry.specs()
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
        source_start = max(prior_summary_indexes, default=-1) + 1
        if (
            source_start < source_end < len(state.items)
            and state.items[source_end - 1].kind == "tool_call"
            and state.items[source_end].kind == "tool_result"
        ):
            source_end -= 1
        if (
            source_start < source_end
            and source_start > 0
            and state.items[source_start - 1].kind == "tool_call"
            and state.items[source_start].kind == "tool_result"
        ):
            source_start += 1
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
                result = await self._context_compactor.compact(source_items)
            except Exception as error:
                context_span.set_error(type(error).__name__)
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
                "replacement": replacement.model_dump(mode="json"),
                "validation": result.validation,
                "trust_level": result.trust_level,
                "nesting_depth": 1,
            },
        )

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
        """以乐观并发方式追加事件, 防止两个写者静默覆盖同一个 run."""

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
                    latest = await self._event_store.load_latest(run_id)
                    if latest and latest.type == EventType.RUN_CANCELLED:
                        raise _RunCancelled from None
                    if latest and latest.type == EventType.STEERING_REQUESTED:
                        continue
                    raise

    async def _refresh_projection(
        self,
        run_id: UUID,
        state: RunState,
        collected_events: list[AgentEvent],
    ) -> None:
        """从当前 sequence 增量追赶; 游标状态可随时由完整事件重建。"""

        new_events = await self._event_store.load_after(run_id, state.last_sequence)
        for event in new_events:
            apply_run_event(state, event)
        collected_events.extend(new_events)

    async def _prior_conversation_messages(
        self, run_id: UUID, *, run_events: list[AgentEvent] | None = None
    ) -> tuple[list[ConversationItem], list[AgentEvent]]:
        """选择近期原文和一级分段摘要, 并返回本次新写入的审计事件。"""

        resolved_run_events = run_events or await self._event_store.load(run_id)
        if not resolved_run_events:
            raise KeyError(f"Run {run_id} was not found.")
        conversation_id = resolved_run_events[0].resolved_conversation_id
        conversation_events = await self._event_store.load_conversation(conversation_id)
        projection = reduce_conversation(
            conversation_events,
            conversation_id=conversation_id,
        )
        run_order = [run.run_id for run in projection.runs]
        current_index = run_order.index(run_id)
        prior_run_ids = set(run_order[:current_index])
        state = reduce_events(resolved_run_events, run_id=run_id)
        selected = [
            message
            for message in projection.messages
            if message.run_id in prior_run_ids and message.run_id != state.retry_of_run_id
        ]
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
        valid_summaries: list[tuple[AgentEvent, ConversationItem]] = []
        covered_ids: set[UUID] = set()
        for event in summary_events:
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
                item = ConversationItem.model_validate(replacement)
            except (TypeError, ValueError):
                continue
            if (
                source_ids
                and source_ids <= active_message_ids
                and item.context_origin == "compacted_summary"
                and item.context_trust == "structure_validated_untrusted"
                and item.role == "user"
            ):
                valid_summaries.append((event, item))
                covered_ids.update(source_ids)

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
            segment = uncovered[:segment_size]
            source_items = [
                ConversationItem.message(message.role, message.content) for message in segment
            ]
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
            source_payload: dict[str, Any] = {
                "message_event_ids": [str(message.event_id) for message in segment],
                "message_count": len(segment),
                "contains_summary": False,
                "sha256": fingerprint,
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
                    result = await self._context_compactor.compact(source_items)
                except Exception as error:
                    context_span.set_error(type(error).__name__)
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
        summary_items = (
            [item for _, item in valid_summaries[-summary_limit:]] if summary_limit else []
        )
        raw_items = [ConversationItem.message(message.role, message.content) for message in recent]
        return [*summary_items, *raw_items], emitted
