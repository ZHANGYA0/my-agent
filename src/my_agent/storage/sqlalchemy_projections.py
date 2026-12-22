"""面向查询的 SQLAlchemy 可丢弃投影; 所有行都可从 AgentEvent 重建。

与 ``sqlalchemy_store.agent_events`` 的事实表不同, 这些表为了搜索、列表和 UI 展示而按
查询方式展开数据。Runtime 和 AgentService 不依赖它们恢复状态; 投影损坏或丢失时,
``ProjectingEventStore.rebuild_projections`` 会清空后按事件顺序重新生成。
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, cast
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    String,
    Table,
    Text,
    and_,
    delete,
    func,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql.elements import ColumnElement

from my_agent.artifacts.models import ArtifactMetadata
from my_agent.domain.events import (
    CONTROL_RUN_OPERATIONS,
    AgentEvent,
    EventType,
    SensitivityLevel,
    legacy_correlation_id,
)
from my_agent.storage.projection_protocol import ConversationSearchHit
from my_agent.storage.sqlalchemy_store import agent_events, load_event_rows, metadata

run_projections = Table(
    "run_projections",
    metadata,
    Column("run_id", String(36), primary_key=True),
    Column("conversation_id", String(36), nullable=False, index=True),
    Column("status", String(24), nullable=False),
    Column("operation", String(40), nullable=False),
    Column("model", String(160), nullable=False),
    Column("last_sequence", Integer, nullable=False),
    Column("output", Text, nullable=True),
    Column("error", Text, nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

message_projections = Table(
    "message_projections",
    metadata,
    Column("event_id", String(36), primary_key=True),
    Column("conversation_id", String(36), nullable=False, index=True),
    Column("run_id", String(36), nullable=False, index=True),
    Column("role", String(20), nullable=False),
    Column("content", Text, nullable=False),
    Column("sensitivity", String(20), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("visible", Boolean, nullable=False),
    Column("excluded", Boolean, nullable=False),
)

tool_call_projections = Table(
    "tool_call_projections",
    metadata,
    Column("run_id", String(36), primary_key=True),
    Column("call_id", String(160), primary_key=True),
    Column("conversation_id", String(36), nullable=False, index=True),
    Column("name", String(160), nullable=False),
    Column("status", String(24), nullable=False),
    Column("risk_level", String(64), nullable=True),
    Column("arguments", JSON, nullable=False),
    Column("output", Text, nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

approval_projections = Table(
    "approval_projections",
    metadata,
    Column("approval_id", String(36), primary_key=True),
    Column("run_id", String(36), nullable=False, index=True),
    Column("conversation_id", String(36), nullable=False, index=True),
    Column("call_id", String(160), nullable=False),
    Column("stage", String(24), nullable=False),
    Column("status", String(24), nullable=False),
    Column("action_digest", String(64), nullable=True),
    Column("preview", JSON, nullable=True),
    Column("requested_at", DateTime(timezone=True), nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=True),
)

eval_record_projections = Table(
    "eval_record_projections",
    metadata,
    Column("record_id", String(36), primary_key=True),
    Column("attempt_id", String(36), nullable=False, unique=True),
    Column("task_id", String(240), nullable=False, index=True),
    Column("task_version", Integer, nullable=False),
    Column("source_run_id", String(36), nullable=False, index=True),
    Column("final_status", String(24), nullable=False),
    Column("grader_passed", Boolean, nullable=False),
    Column("duration_ms", Float(), nullable=False),
    Column("input_tokens", Integer, nullable=False),
    Column("output_tokens", Integer, nullable=False),
    Column("cost_usd", Float(), nullable=True),
    Column("payload", JSON, nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False),
)

# 每个 Run 一条消费游标。apply 要求下一条事件 sequence 恰好等于 last_sequence + 1:
# 更小表示重复投影, 可安全跳过; 更大表示中间事实缺失, 必须报错并全量 rebuild, 不能猜。
projection_cursors = Table(
    "projection_cursors",
    metadata,
    Column("run_id", String(36), primary_key=True),
    Column("last_sequence", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

artifact_projections = Table(
    "artifact_projections",
    metadata,
    Column("artifact_id", String(80), primary_key=True),
    Column("sha256", String(64), nullable=False),
    Column("total_bytes", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

artifact_reference_projections = Table(
    "artifact_reference_projections",
    metadata,
    Column("event_id", String(36), primary_key=True),
    Column("artifact_id", String(80), nullable=False, index=True),
    Column("conversation_id", String(36), nullable=False, index=True),
    Column("run_id", String(36), nullable=False, index=True),
    Column("source_call_id", String(160), nullable=True),
    Column("source_kind", String(40), nullable=False),
    Column("filename", String(500), nullable=False),
    Column("media_type", String(160), nullable=False),
    Column("sensitivity", String(20), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


class ProjectionGapError(RuntimeError):
    """投影看到非连续序号; 必须显式重建, 不能猜测缺失事实。"""


class ProjectionConflictError(RuntimeError):
    """同一稳定 ID 投影出冲突的不可变元数据。"""


class SqlAlchemyProjectionStore:
    """SQLite/PostgreSQL 共用的查询投影 adapter。

    ``apply`` 保证单 Run 顺序消费; ``rebuild`` 清空全部派生表后重放事实; 搜索和 artifact
    查询只读派生表, 以换取简单、快速的 SQL。
    """

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def load_pending_events(self) -> list[AgentEvent]:
        """Filter by persisted Run cursor in SQL before loading or decoding any payload."""

        statement = (
            select(agent_events)
            .outerjoin(projection_cursors, agent_events.c.run_id == projection_cursors.c.run_id)
            .where(agent_events.c.sequence > func.coalesce(projection_cursors.c.last_sequence, 0))
            .order_by(agent_events.c.run_id, agent_events.c.sequence)
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
            return await load_event_rows(connection, rows)

    async def apply(self, event: AgentEvent) -> None:
        """在单事务中应用一条事件, 并在成功后推进该 Run 的投影游标。"""

        async with self.engine.begin() as connection:
            current = (
                await connection.execute(
                    select(projection_cursors.c.last_sequence).where(
                        projection_cursors.c.run_id == str(event.run_id)
                    )
                )
            ).scalar_one_or_none()
            current_sequence = int(current or 0)
            if event.sequence <= current_sequence:
                # 同一事实可能因启动重建或调用方重试再次到达; 游标已覆盖时视为幂等成功。
                return
            if event.sequence != current_sequence + 1:
                # 不允许跨过缺失事件更新视图, 否则查询结果会呈现一个从未真实存在的状态。
                raise ProjectionGapError(
                    f"Projection expected sequence {current_sequence + 1}, got {event.sequence}."
                )
            await self._apply_event(connection, event)
            await _upsert(
                connection,
                projection_cursors,
                {"run_id": str(event.run_id)},
                {"last_sequence": event.sequence, "updated_at": event.occurred_at},
            )

    async def rebuild(self, events: list[AgentEvent]) -> None:
        """清空派生数据并按 Run、sequence 的稳定顺序重放全部事实。

        先删引用/明细表再删 Run 表, 兼容未来可能增加的外键约束; 清空与逐条 apply 分开事务,
        若中途失败, 外层会把投影标记为 dirty, 下次启动可再次完整重建。
        """

        async with self.engine.begin() as connection:
            for table in (
                projection_cursors,
                artifact_reference_projections,
                artifact_projections,
                eval_record_projections,
                approval_projections,
                tool_call_projections,
                message_projections,
                run_projections,
            ):
                await connection.execute(delete(table))
        for event in sorted(events, key=lambda item: (str(item.run_id), item.sequence)):
            await self.apply(event)

    async def search_conversations(
        self,
        query: str,
        *,
        limit: int = 20,
        include_restricted: bool = False,
        conversation_ids: Collection[UUID] | None = None,
    ) -> list[ConversationSearchHit]:
        normalized = query.strip()
        if not normalized or limit < 1:
            return []
        if conversation_ids is not None and not conversation_ids:
            return []
        escaped = normalized.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conditions: list[ColumnElement[bool]] = [
            message_projections.c.visible.is_(True),
            message_projections.c.excluded.is_(False),
            func.lower(message_projections.c.content).like(f"%{escaped}%", escape="\\"),
        ]
        if conversation_ids is not None:
            conditions.append(
                message_projections.c.conversation_id.in_(
                    [str(conversation_id) for conversation_id in conversation_ids]
                )
            )
        if not include_restricted:
            conditions.append(
                message_projections.c.sensitivity != SensitivityLevel.RESTRICTED.value
            )
        statement = (
            select(message_projections)
            .where(and_(*conditions))
            .order_by(message_projections.c.occurred_at.desc())
            .limit(min(limit, 100))
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
        return [
            ConversationSearchHit(
                conversation_id=UUID(str(row["conversation_id"])),
                run_id=UUID(str(row["run_id"])),
                event_id=UUID(str(row["event_id"])),
                role=str(row["role"]),
                snippet=_snippet(str(row["content"]), normalized),
                sensitivity=SensitivityLevel(str(row["sensitivity"])),
            )
            for row in rows
        ]

    async def list_artifacts(
        self,
        conversation_id: UUID,
        *,
        include_restricted: bool = False,
    ) -> list[ArtifactMetadata]:
        conditions = [artifact_reference_projections.c.conversation_id == str(conversation_id)]
        if not include_restricted:
            conditions.append(
                artifact_reference_projections.c.sensitivity != SensitivityLevel.RESTRICTED.value
            )
        statement = (
            select(
                artifact_reference_projections.c.artifact_id,
                artifact_projections.c.sha256,
                artifact_projections.c.total_bytes,
                artifact_reference_projections.c.media_type,
                artifact_reference_projections.c.filename,
                artifact_reference_projections.c.source_kind,
                artifact_reference_projections.c.source_call_id,
                artifact_reference_projections.c.event_id,
                artifact_reference_projections.c.run_id,
                artifact_reference_projections.c.conversation_id,
                artifact_reference_projections.c.sensitivity,
                artifact_reference_projections.c.created_at,
            )
            .select_from(
                artifact_reference_projections.join(
                    artifact_projections,
                    artifact_reference_projections.c.artifact_id
                    == artifact_projections.c.artifact_id,
                )
            )
            .where(and_(*conditions))
            .order_by(artifact_reference_projections.c.created_at.desc())
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
        return [ArtifactMetadata.model_validate(dict(row)) for row in rows]

    async def counts(self) -> dict[str, int]:
        result: dict[str, int] = {}
        async with self.engine.connect() as connection:
            for name, table in (
                ("runs", run_projections),
                ("messages", message_projections),
                ("tool_calls", tool_call_projections),
                ("approvals", approval_projections),
                ("eval_records", eval_record_projections),
                ("artifacts", artifact_projections),
                ("artifact_references", artifact_reference_projections),
            ):
                result[name] = int(
                    (await connection.execute(select(func.count()).select_from(table))).scalar_one()
                )
        return result

    async def _apply_event(self, connection: AsyncConnection, event: AgentEvent) -> None:
        """把领域事件映射到一个或多个查询表。

        这里的 update/upsert 只改变“如何查询和展示”, 不改变 AgentEvent。Run 生命周期更新
        run_projections; 可见消息更新 message_projections; 工具、审批、评测和产物分别进入
        专用表。
        """

        payload = event.payload
        run_id = str(event.run_id)
        conversation_id = str(event.resolved_conversation_id)
        if event.type == EventType.RUN_STARTED:
            operation = str(payload.get("operation", "start"))
            await _upsert(
                connection,
                run_projections,
                {"run_id": run_id},
                {
                    "conversation_id": conversation_id,
                    "status": "running",
                    "operation": operation,
                    "model": str(payload.get("model", "")),
                    "last_sequence": event.sequence,
                    "output": None,
                    "error": None,
                    "started_at": event.occurred_at,
                    "updated_at": event.occurred_at,
                },
            )
            if operation not in CONTROL_RUN_OPERATIONS:
                await _upsert(
                    connection,
                    message_projections,
                    {"event_id": str(event.id)},
                    {
                        "conversation_id": conversation_id,
                        "run_id": run_id,
                        "role": "user",
                        "content": str(payload.get("input", "")),
                        "sensitivity": event.sensitivity.value,
                        "occurred_at": event.occurred_at,
                        "visible": True,
                        "excluded": False,
                    },
                )
        else:
            values: dict[str, Any] = {
                "last_sequence": event.sequence,
                "updated_at": event.occurred_at,
            }
            if event.type == EventType.RUN_PAUSED:
                values["status"] = "paused"
            elif event.type == EventType.RUN_COMPLETED:
                values.update(status="completed", output=str(payload.get("output", "")))
            elif event.type in {EventType.RUN_FAILED, EventType.RUN_BUDGET_EXHAUSTED}:
                values.update(
                    status="failed",
                    error=str(payload.get("error", payload.get("reason", ""))),
                )
            elif event.type == EventType.RUN_CANCELLED:
                values["status"] = "cancelled"
            await connection.execute(
                update(run_projections).where(run_projections.c.run_id == run_id).values(**values)
            )

        if event.type == EventType.MESSAGE_COMPLETED:
            role = str(payload.get("role", "assistant"))
            if role in {"user", "assistant"}:
                await _upsert(
                    connection,
                    message_projections,
                    {"event_id": str(event.id)},
                    {
                        "conversation_id": conversation_id,
                        "run_id": run_id,
                        "role": role,
                        "content": str(payload.get("content", "")),
                        "sensitivity": event.sensitivity.value,
                        "occurred_at": event.occurred_at,
                        "visible": True,
                        "excluded": False,
                    },
                )
        elif event.type == EventType.STEERING_REQUESTED:
            # requested 时先保存但不可见: 用户纠偏尚未到 Runtime 安全点, 不能提前出现在
            # 会话搜索或 UI 历史中。
            await _upsert(
                connection,
                message_projections,
                {"event_id": str(event.id)},
                {
                    "conversation_id": conversation_id,
                    "run_id": run_id,
                    "role": "user",
                    "content": str(payload.get("input", "")),
                    "sensitivity": event.sensitivity.value,
                    "occurred_at": event.occurred_at,
                    "visible": False,
                    "excluded": False,
                },
            )
        elif event.type == EventType.STEERING_APPLIED:
            # applied 事件引用一个或多个 request_event_id; 此刻这些用户消息才真正进入会话。
            request_ids = [str(value) for value in payload.get("request_event_ids", [])]
            if request_ids:
                await connection.execute(
                    update(message_projections)
                    .where(message_projections.c.event_id.in_(request_ids))
                    .values(visible=True)
                )
        elif event.type == EventType.CONVERSATION_UNDO_APPLIED:
            # Undo 不删除消息行, 只标记 excluded。这样搜索默认隐藏它, 审计和重建仍能证明
            # 消息曾存在以及后来被哪个控制 Run 撤销。
            await connection.execute(
                update(message_projections)
                .where(message_projections.c.run_id == str(payload.get("target_run_id", "")))
                .values(excluded=True)
            )

        raw_call = payload.get("call")
        if isinstance(raw_call, dict):
            call = cast(dict[str, Any], raw_call)
            call_id = str(call.get("call_id", ""))
            name = str(call.get("name", ""))
            if call_id and name:
                await self._apply_tool_event(
                    connection, event, call_id, name, call, conversation_id
                )

        if event.type == EventType.EVAL_RECORDED:
            await _upsert(
                connection,
                eval_record_projections,
                {"record_id": str(payload["record_id"])},
                {
                    "attempt_id": str(payload["attempt_id"]),
                    "task_id": str(payload["task_id"]),
                    "task_version": int(payload["task_version"]),
                    "source_run_id": str(payload["source_run_id"]),
                    "final_status": str(payload["final_status"]),
                    "grader_passed": bool(payload["grader_passed"]),
                    "duration_ms": float(payload["duration_ms"]),
                    "input_tokens": int(payload.get("input_tokens", 0)),
                    "output_tokens": int(payload.get("output_tokens", 0)),
                    "cost_usd": payload.get("cost_usd"),
                    "payload": payload,
                    "recorded_at": event.occurred_at,
                },
            )
        elif event.type == EventType.ARTIFACT_CREATED:
            await self._apply_artifact_event(connection, event)

    async def _apply_artifact_event(self, connection: AsyncConnection, event: AgentEvent) -> None:
        artifact_id = event.artifact_id
        if artifact_id is None:
            raise ProjectionConflictError("Artifact event has no artifact_id.")
        payload = event.payload
        immutable = {
            "sha256": str(payload["sha256"]),
            "total_bytes": int(payload["total_bytes"]),
        }
        existing = (
            (
                await connection.execute(
                    select(
                        artifact_projections.c.sha256,
                        artifact_projections.c.total_bytes,
                    ).where(artifact_projections.c.artifact_id == artifact_id)
                )
            )
            .mappings()
            .one_or_none()
        )
        if existing is None:
            await connection.execute(
                artifact_projections.insert().values(
                    artifact_id=artifact_id,
                    **immutable,
                    created_at=event.occurred_at,
                )
            )
        elif any(existing[name] != value for name, value in immutable.items()):
            raise ProjectionConflictError("Artifact content metadata is immutable.")
        await _upsert(
            connection,
            artifact_reference_projections,
            {"event_id": str(event.id)},
            {
                "artifact_id": artifact_id,
                "conversation_id": str(event.resolved_conversation_id),
                "run_id": str(event.run_id),
                "source_call_id": payload.get("source_call_id"),
                "source_kind": str(payload["source_kind"]),
                "filename": str(payload["filename"]),
                "media_type": str(payload["media_type"]),
                "sensitivity": event.sensitivity.value,
                "created_at": event.occurred_at,
            },
        )

    async def _apply_tool_event(
        self,
        connection: AsyncConnection,
        event: AgentEvent,
        call_id: str,
        name: str,
        call: dict[str, Any],
        conversation_id: str,
    ) -> None:
        status_by_type = {
            EventType.TOOL_PROPOSED: "proposed",
            EventType.TOOL_APPROVAL_REQUIRED: "approval_required",
            EventType.TOOL_APPROVED: "approved",
            EventType.TOOL_DENIED: "denied",
            EventType.TOOL_STARTED: "started",
            EventType.TOOL_COMPLETED: "completed",
            EventType.TOOL_FAILED: "failed",
        }
        status = status_by_type.get(event.type)
        if status is not None:
            keys = {"run_id": str(event.run_id), "call_id": call_id}
            delta: dict[str, Any] = {"status": status, "updated_at": event.occurred_at}
            if event.payload.get("risk_level") is not None:
                delta["risk_level"] = event.payload["risk_level"]
            if event.type == EventType.TOOL_STARTED:
                delta["started_at"] = event.occurred_at
            if event.type in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED}:
                delta["output"] = str(event.payload.get("output", ""))
            predicate = and_(
                tool_call_projections.c.run_id == keys["run_id"],
                tool_call_projections.c.call_id == call_id,
            )
            result = await connection.execute(
                update(tool_call_projections).where(predicate).values(**delta)
            )
            if result.rowcount == 0:
                insert_values: dict[str, Any] = {
                    **keys,
                    "conversation_id": conversation_id,
                    "name": name,
                    "risk_level": event.payload.get("risk_level"),
                    "arguments": call.get("arguments", {}),
                    "output": None,
                    "started_at": None,
                }
                insert_values.update(delta)
                await connection.execute(tool_call_projections.insert().values(**insert_values))
        if event.type == EventType.TOOL_APPROVAL_REQUIRED:
            approval_id = event.approval_id or legacy_correlation_id("approval", event.id)
            await _upsert(
                connection,
                approval_projections,
                {"approval_id": str(approval_id)},
                {
                    "run_id": str(event.run_id),
                    "conversation_id": conversation_id,
                    "call_id": call_id,
                    "stage": str(event.payload.get("stage", "approval")),
                    "status": "pending",
                    "action_digest": event.payload.get("action_digest"),
                    "preview": event.payload.get("preview"),
                    "requested_at": event.occurred_at,
                    "decided_at": None,
                },
            )
        elif event.type in {EventType.TOOL_APPROVED, EventType.TOOL_DENIED}:
            approval_id = event.approval_id or legacy_correlation_id("approval", event.id)
            await connection.execute(
                update(approval_projections)
                .where(approval_projections.c.approval_id == str(approval_id))
                .values(
                    status="approved" if event.type == EventType.TOOL_APPROVED else "denied",
                    decided_at=event.occurred_at,
                )
            )


async def _upsert(
    connection: AsyncConnection,
    table: Table,
    keys: dict[str, Any],
    values: dict[str, Any],
) -> None:
    """先按稳定键更新, 找不到再插入, 使事件重放保持幂等。"""

    predicate = and_(*(table.c[name] == value for name, value in keys.items()))
    result = await connection.execute(update(table).where(predicate).values(**values))
    if result.rowcount == 0:
        await connection.execute(table.insert().values(**keys, **values))


def _snippet(content: str, query: str, *, radius: int = 80) -> str:
    position = content.casefold().find(query.casefold())
    if position < 0:
        return content[: radius * 2]
    start = max(0, position - radius)
    end = min(len(content), position + len(query) + radius)
    prefix = "…" if start else ""
    suffix = "…" if end < len(content) else ""
    return f"{prefix}{content[start:end]}{suffix}"
