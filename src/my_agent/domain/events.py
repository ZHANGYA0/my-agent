"""Runtime 的事件语言.

事件名描述已经发生的事实, 不描述命令. 例如 `tool.proposed` 只说明模型提出调用,
不能被误解为工具已经获准执行.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import BaseModel, Field

CONTROL_RUN_OPERATIONS = frozenset(
    {
        "undo",
        "authorization_revoke",
        "session_permission",
        "eval_record",
        "compact",
    }
)


class EventType(StrEnum):
    """所有可持久化事件类型, 按 run、turn、model、tool 和 context 分组."""

    RUN_STARTED = "run.started"
    RUN_PAUSED = "run.paused"
    HUMAN_INPUT_RESUMED = "human_input.resumed"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    RUN_CANCELLED = "run.cancelled"
    RUN_RETRY_STARTED = "run.retry_started"
    RUN_BUDGET_EXHAUSTED = "run.budget_exhausted"
    PLAN_UPDATED = "plan.updated"
    RUNTIME_REPETITION_HINT = "runtime.repetition_hint"
    RUN_SUMMARY_REQUESTED = "run.summary_requested"
    CONVERSATION_UNDO_APPLIED = "conversation.undo_applied"
    STEERING_REQUESTED = "steering.requested"
    STEERING_APPLIED = "steering.applied"
    TURN_STARTED = "turn.started"
    TURN_COMPLETED = "turn.completed"
    MESSAGE_COMPLETED = "message.completed"
    MESSAGE_DELTA = "message.delta"
    MODEL_STARTED = "model.started"
    MODEL_COMPLETED = "model.completed"
    MODEL_FAILED = "model.failed"
    MODEL_ROUTE_SELECTED = "model.route_selected"
    MODEL_FALLBACK = "model.fallback"
    TOOL_PROPOSED = "tool.proposed"
    TOOL_ACTION_PREVIEWED = "tool.action_previewed"
    TOOL_AUTHORIZED = "tool.authorized"
    TOOL_APPROVAL_REQUIRED = "tool.approval_required"
    TOOL_APPROVED = "tool.approved"
    TOOL_DENIED = "tool.denied"
    TOOL_STARTED = "tool.started"
    TOOL_PROGRESS = "tool.progress"
    TOOL_COMPLETED = "tool.completed"
    TOOL_FAILED = "tool.failed"
    SESSION_PERMISSION_SET = "authorization.session_set"
    AUTHORIZATION_GRANTED = "authorization.granted"
    AUTHORIZATION_REVOKED = "authorization.revoked"
    PROJECT_CREATED = "project.created"
    PROJECT_UPDATED = "project.updated"
    PROJECT_CONVERSATION_LINKED = "project.conversation_linked"
    PROJECT_ATTACHMENT_REMOVED = "project.attachment_removed"
    SOURCE_DISCOVERED = "source.discovered"
    SOURCE_READ = "source.read"
    ARTIFACT_CREATED = "artifact.created"
    EVAL_RECORDED = "eval.recorded"
    EVAL_DATASET_FROZEN = "eval.dataset_frozen"
    EVAL_RUN_STARTED = "eval.run_started"
    EVAL_ATTEMPT_RECORDED = "eval.attempt_recorded"
    EVAL_GATE_EVALUATED = "eval.gate_evaluated"
    EVAL_RUN_COMPLETED = "eval.run_completed"
    CONTEXT_COMPACTED = "context.compacted"
    TOOL_RESULT_SUMMARY = "context.tool_result_summary"
    CONTEXT_COMPACTION_FAILED = "context.compaction_failed"
    CONVERSATION_CONTEXT_COMPACTED = "context.conversation_compacted"
    CONTEXT_WINDOW_SELECTED = "context.window_selected"


class SensitivityLevel(StrEnum):
    """事件内容的最小访问分级; 它描述数据, 不授予任何权限."""

    PUBLIC = "public"
    INTERNAL = "internal"
    SENSITIVE = "sensitive"
    RESTRICTED = "restricted"


_INTERNAL_EVENT_TYPES = frozenset(
    {
        EventType.RUN_PAUSED,
        EventType.RUN_CANCELLED,
        EventType.RUN_RETRY_STARTED,
        EventType.RUN_BUDGET_EXHAUSTED,
        EventType.CONVERSATION_UNDO_APPLIED,
        EventType.STEERING_APPLIED,
        EventType.TURN_STARTED,
        EventType.TURN_COMPLETED,
        EventType.MODEL_STARTED,
        EventType.MODEL_ROUTE_SELECTED,
        EventType.MODEL_FALLBACK,
        EventType.CONTEXT_WINDOW_SELECTED,
        EventType.EVAL_DATASET_FROZEN,
        EventType.EVAL_RUN_STARTED,
        EventType.EVAL_ATTEMPT_RECORDED,
        EventType.EVAL_GATE_EVALUATED,
        EventType.EVAL_RUN_COMPLETED,
    }
)


def default_sensitivity(event_type: EventType) -> SensitivityLevel:
    """按事件语义给出保守默认值, 正文、参数、结果和错误一律视为敏感."""

    if event_type in _INTERNAL_EVENT_TYPES:
        return SensitivityLevel.INTERNAL
    return SensitivityLevel.SENSITIVE


def legacy_correlation_id(kind: Literal["model_call", "approval"], event_id: UUID) -> UUID:
    """为缺少显式关联 ID 的旧事件生成稳定投影值, 不改写历史事实."""

    return uuid5(NAMESPACE_URL, f"my-agent:{kind}:{event_id}")


def correlation_field_error(
    event_type: EventType,
    *,
    model_call_id: UUID | None,
    approval_id: UUID | None,
    artifact_id: str | None = None,
) -> str | None:
    """返回新事件关联字段的语义错误; None 表示可以写入."""

    model_events = {
        EventType.MODEL_STARTED,
        EventType.MODEL_COMPLETED,
        EventType.MODEL_FAILED,
        EventType.MODEL_ROUTE_SELECTED,
        EventType.MODEL_FALLBACK,
    }
    if event_type in model_events and model_call_id is None:
        return f"{event_type.value} requires model_call_id."
    if event_type not in model_events and model_call_id is not None:
        return f"model_call_id is not valid for {event_type.value}."
    approval_events = {
        EventType.TOOL_APPROVAL_REQUIRED,
        EventType.RUN_PAUSED,
        EventType.TOOL_APPROVED,
        EventType.TOOL_DENIED,
    }
    if event_type in approval_events - {EventType.TOOL_DENIED} and approval_id is None:
        return f"{event_type.value} requires approval_id."
    if event_type not in approval_events and approval_id is not None:
        return f"approval_id is not valid for {event_type.value}."
    if event_type == EventType.ARTIFACT_CREATED:
        if artifact_id is None:
            return "artifact.created requires artifact_id."
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", artifact_id):
            return "artifact_id must be a sha256 content address."
    elif artifact_id is not None:
        return f"artifact_id is not valid for {event_type.value}."
    return None


CURRENT_EVENT_SCHEMA_VERSION = 23
MINIMUM_READABLE_EVENT_SCHEMA_VERSION = 1


class AgentEvent(BaseModel):
    """Runtime 产生的一条不可变事实.

    sequence 由存储层分配. payload 必须保持 JSON 可序列化, 从而在不导入任何
    Provider SDK 的情况下重放 run.
    """

    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    # Phase 1 起, 一个 Conversation 可包含多个顺序执行的 Run。历史 v1 事件没有
    # conversation_id, 读取时按 run_id 解释, 保持旧事件可重放。
    conversation_id: UUID | None = None
    # 仅 run.started 使用, 指向同一 Conversation 的前一个 Run。这个稳定链接既定义
    # 会话顺序, 也让存储层可以拒绝从同一父 Run 并发分叉的 Follow-up。
    parent_run_id: UUID | None = None
    # 指向直接导致本事实的前一事件。Run 内形成线性链; Follow-up 的首事件指向
    # 父 Run 的末事件。它只表达因果关系, 不替代 run/conversation 投影。
    parent_event_id: UUID | None = None
    # 一次 Provider 调用从 started 到 completed/failed 共用同一 ID。
    model_call_id: UUID | None = None
    # 一次人工审批从 required/paused 到 approved/denied 共用同一 ID。
    approval_id: UUID | None = None
    # 内容寻址 ID 只随 artifact.created 持久化; 二进制保存在可替换 blob adapter。
    artifact_id: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    sequence: int = Field(ge=1)
    type: EventType
    # 分级用于导出、检索和观测适配器做最小披露; 绝不能被解释成 capability。
    # 缺少该字段的 v1/v2 事件按 sensitive 读取, 避免旧数据因升级被意外公开。
    sensitivity: SensitivityLevel = SensitivityLevel.SENSITIVE
    payload: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # Payload 结构发生不兼容变化时提升版本, 为旧事件迁移保留依据.
    schema_version: int = CURRENT_EVENT_SCHEMA_VERSION

    @property
    def resolved_conversation_id(self) -> UUID:
        """兼容缺少 conversation_id 的 v1 事件。"""

        return self.conversation_id or self.run_id
