"""基于 SQLAlchemy 的持久化事实 EventStore。

同一实现可通过异步 URL 连接 SQLite 或 PostgreSQL。SQLAlchemy 只存在于 storage adapter,
不会进入 Runtime 和领域模型。

每个 Run 是一条 append-only 事件流:

* ``(run_id, sequence)`` 保证 Run 内顺序唯一;
* ``conversation_id`` 把多个 Run 归到同一会话;
* ``parent_run_id`` 连接会话轮次, ``parent_event_id`` 连接精确事件因果链;
* ``model_call_id / approval_id / artifact_id`` 关联跨事件操作;
* ``payload`` 保存领域数据, ``sensitivity`` 控制读取和观测时的暴露级别。

写入不更新独立 RunState 表。读取后由 ``runtime.reducer`` 重放事件得到当前状态, 因此本类
最重要的职责是保证事件顺序、归属和因果引用永远合法。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    case,
    func,
    literal,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.sql.elements import ColumnElement

from my_agent.domain.events import (
    AgentEvent,
    EventType,
    SensitivityLevel,
    correlation_field_error,
    default_sensitivity,
)
from my_agent.storage.migrations.runner import upgrade_database
from my_agent.storage.protocol import ConcurrencyError
from my_agent.storage.result_slices import pack_page, slice_source, source_id, unpack_pages

metadata = MetaData()

# `(run_id, sequence)` 是复合主键, 保证一条 run 内事件顺序唯一.
agent_events = Table(
    "agent_events",
    metadata,
    Column("run_id", String(36), primary_key=True),
    Column("sequence", Integer, primary_key=True),
    Column("conversation_id", String(36), nullable=False, index=True),
    Column("parent_run_id", String(36), nullable=True, unique=True),
    Column("parent_event_id", String(36), nullable=True, unique=True),
    Column("model_call_id", String(36), nullable=True, index=True),
    Column("approval_id", String(36), nullable=True, index=True),
    Column("artifact_id", String(80), nullable=True, index=True),
    Column("id", String(36), nullable=False, unique=True),
    Column("type", String(80), nullable=False),
    Column("sensitivity", String(20), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("schema_version", Integer, nullable=False),
)


class SqlAlchemyEventStore:
    """SQLite 与 PostgreSQL 共用的 EventStore adapter.

    PostgreSQL 使用事务级 advisory lock 串行化同一 Run 的 sequence 分配;
    ``expected_sequence`` 继续负责发现读取旧状态后才提交的过期写者。SQLite 由数据库事务
    和复合主键提供最终冲突保护。
    """

    def __init__(self, database_url: str, *, echo: bool = False) -> None:
        self._database_url = database_url
        self.engine: AsyncEngine = create_async_engine(database_url, echo=echo)

    async def initialize(self) -> None:
        """执行版本化迁移到最新 revision."""

        await upgrade_database(self._database_url)

    async def append(
        self,
        run_id: UUID,
        event_type: EventType,
        payload: dict[str, Any],
        *,
        expected_sequence: int | None = None,
        conversation_id: UUID | None = None,
        parent_run_id: UUID | None = None,
        parent_event_id: UUID | None = None,
        model_call_id: UUID | None = None,
        approval_id: UUID | None = None,
        artifact_id: str | None = None,
        sensitivity: SensitivityLevel | None = None,
    ) -> AgentEvent:
        """在一个事务内读取最新序号、校验因果关系并追加事件。

        写入步骤:

        1. 校验事件类型要求的关联 ID;
        2. 对 PostgreSQL 的相同 run_id 获取事务锁;
        3. 读取当前最大 sequence, 并检查调用方的 expected_sequence;
        4. 固定 conversation_id, 解析应该指向的 parent_event_id;
        5. 构造领域 AgentEvent 并插入数据库;
        6. 唯一键冲突统一转换成 ConcurrencyError。
        """

        # 某些事件必须携带对应关联 ID, 例如 model.completed 必须能追溯到 model.started。
        correlation_error = correlation_field_error(
            event_type,
            model_call_id=model_call_id,
            approval_id=approval_id,
            artifact_id=artifact_id,
        )
        if correlation_error is not None:
            raise ConcurrencyError(correlation_error)
        async with self.engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                # 锁仅持续当前事务; 相同 run_id 的写者会排队, 不同 run 可并发.
                await connection.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:run_id))"),
                    {"run_id": str(run_id)},
                )
            # 读取此 run 当前最后序号. expected_sequence 用于发现过期写者.
            statement = select(func.max(agent_events.c.sequence)).where(
                agent_events.c.run_id == str(run_id)
            )
            current = (await connection.execute(statement)).scalar_one_or_none() or 0
            if expected_sequence is not None and expected_sequence != current:
                # 调用方基于旧 sequence 做出的决定已经过期, 必须重新加载事件并重新判断,
                # 不能盲目把事件接到别人刚写入的新事实之后。
                raise ConcurrencyError(
                    f"Run {run_id} expected sequence {expected_sequence}, actual {current}."
                )
            if current and parent_run_id is not None:
                raise ConcurrencyError("parent_run_id is only valid on the first run event.")
            if parent_run_id is not None and event_type != EventType.RUN_STARTED:
                raise ConcurrencyError("parent_run_id is only valid for run.started.")
            existing_conversation_id: UUID | None = None
            if current:
                raw_conversation_id = (
                    await connection.execute(
                        select(agent_events.c.conversation_id)
                        .where(agent_events.c.run_id == str(run_id))
                        .limit(1)
                    )
                ).scalar_one()
                existing_conversation_id = UUID(str(raw_conversation_id))
            resolved_conversation_id = conversation_id or existing_conversation_id or run_id
            if (
                existing_conversation_id is not None
                and resolved_conversation_id != existing_conversation_id
            ):
                raise ConcurrencyError(f"Run {run_id} cannot change conversation_id.")
            resolved_parent_event_id = await self._resolve_parent_event_id(
                connection,
                run_id,
                current=current,
                parent_run_id=parent_run_id,
                parent_event_id=parent_event_id,
                conversation_id=resolved_conversation_id,
            )
            event = AgentEvent(
                # sequence 和 parent_event_id 都由存储层在同一事务中确定, 避免 Runtime 在并发
                # 环境下猜测最终位置。
                run_id=run_id,
                conversation_id=resolved_conversation_id,
                parent_run_id=parent_run_id,
                parent_event_id=resolved_parent_event_id,
                model_call_id=model_call_id,
                approval_id=approval_id,
                artifact_id=artifact_id,
                sequence=current + 1,
                type=event_type,
                sensitivity=sensitivity or default_sensitivity(event_type),
                payload=payload,
            )
            stored = event
            source = slice_source(event)
            if source:
                run, call_id = source
                statement = (
                    select(agent_events)
                    .where(
                        agent_events.c.run_id == str(run),
                        agent_events.c.conversation_id == str(resolved_conversation_id),
                        agent_events.c.type.in_(
                            [
                                EventType.TOOL_COMPLETED.value,
                                EventType.TOOL_FAILED.value,
                                EventType.HUMAN_INPUT_RESUMED.value,
                            ]
                        ),
                        agent_events.c.payload["call"]["call_id"].as_string() == call_id,
                    )
                    .order_by(agent_events.c.sequence)
                    .limit(1)
                )
                row = (await connection.execute(statement)).mappings().first()
                if row is not None:
                    stored = pack_page(event, row_to_event(row))
            try:
                await connection.execute(
                    agent_events.insert().values(
                        run_id=str(event.run_id),
                        sequence=event.sequence,
                        conversation_id=str(event.resolved_conversation_id),
                        parent_run_id=(str(event.parent_run_id) if event.parent_run_id else None),
                        parent_event_id=(
                            str(event.parent_event_id) if event.parent_event_id else None
                        ),
                        model_call_id=(str(event.model_call_id) if event.model_call_id else None),
                        approval_id=(str(event.approval_id) if event.approval_id else None),
                        artifact_id=event.artifact_id,
                        id=str(event.id),
                        type=event.type.value,
                        sensitivity=event.sensitivity.value,
                        payload=stored.payload,
                        occurred_at=event.occurred_at,
                        schema_version=event.schema_version,
                    )
                )
            except IntegrityError as error:
                raise ConcurrencyError(
                    f"Concurrent append detected for run {run_id} at sequence {current + 1}."
                ) from error
            return event

    async def _resolve_parent_event_id(
        self,
        connection: Any,
        run_id: UUID,
        *,
        current: int,
        parent_run_id: UUID | None,
        parent_event_id: UUID | None,
        conversation_id: UUID,
    ) -> UUID | None:
        """计算新事件的唯一合法父事件, 并验证调用方显式指定值。

        Run 内后续事件必须指向同 Run 的上一条事件; 新子 Run 的首事件必须指向父 Run 的
        最后一条事件; 根 Run 首事件没有父事件。三种情况共同形成验收脚本检查的完整因果链。
        """

        if current:
            previous_row = (
                (
                    await connection.execute(
                        select(agent_events.c.id, agent_events.c.type)
                        .where(agent_events.c.run_id == str(run_id))
                        .order_by(agent_events.c.sequence.desc())
                        .limit(1)
                    )
                )
                .mappings()
                .one()
            )
            if previous_row["type"] in {
                EventType.RUN_COMPLETED.value,
                EventType.RUN_FAILED.value,
                EventType.RUN_CANCELLED.value,
                EventType.RUN_BUDGET_EXHAUSTED.value,
            }:
                # 一旦出现终态事件, 事件流永久封口。重试或撤销必须创建新 Run, 不能追加到
                # 已结束的 Run 上。
                raise ConcurrencyError(f"Run {run_id} is terminal and cannot accept new events.")
            previous_id = UUID(str(previous_row["id"]))
            if parent_event_id is not None and parent_event_id != previous_id:
                raise ConcurrencyError("parent_event_id must reference the previous run event.")
            return previous_id
        if parent_run_id is None:
            if parent_event_id is not None:
                raise ConcurrencyError("A root run cannot have parent_event_id.")
            return None
        parent_row = (
            (
                await connection.execute(
                    select(agent_events.c.id, agent_events.c.conversation_id)
                    .where(agent_events.c.run_id == str(parent_run_id))
                    .order_by(agent_events.c.sequence.desc())
                    .limit(1)
                )
            )
            .mappings()
            .one_or_none()
        )
        if parent_row is None:
            raise ConcurrencyError(f"Parent run {parent_run_id} was not found.")
        latest_id = UUID(str(parent_row["id"]))
        if UUID(str(parent_row["conversation_id"])) != conversation_id:
            raise ConcurrencyError("Parent event must belong to the same conversation.")
        if parent_event_id is not None and parent_event_id != latest_id:
            raise ConcurrencyError("parent_event_id must reference the parent run's latest event.")
        return latest_id

    async def load(self, run_id: UUID) -> list[AgentEvent]:
        """按 sequence 读取完整事件流, 供 reducer 确定性重放."""

        statement = (
            select(agent_events)
            .where(agent_events.c.run_id == str(run_id))
            .order_by(agent_events.c.sequence)
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
            return await load_event_rows(connection, rows)

    async def load_after(self, run_id: UUID, sequence: int) -> list[AgentEvent]:
        """按 sequence 增量读取事件, 投影丢失时仍可回退到 load 全量重建."""

        statement = (
            select(agent_events)
            .where(
                agent_events.c.run_id == str(run_id),
                agent_events.c.sequence > sequence,
            )
            .order_by(agent_events.c.sequence)
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
            return await load_event_rows(connection, rows)

    async def load_latest(self, run_id: UUID) -> AgentEvent | None:
        """只读取 Run 末事件, 用于存在性、终态和乐观并发检查."""

        statement = (
            select(agent_events)
            .where(agent_events.c.run_id == str(run_id))
            .order_by(agent_events.c.sequence.desc())
            .limit(1)
        )
        async with self.engine.connect() as connection:
            row = (await connection.execute(statement)).mappings().one_or_none()
            return (await load_event_rows(connection, [row]))[0] if row is not None else None

    async def load_for_state(
        self,
        run_id: UUID,
        *,
        after_sequence: int = 0,
    ) -> list[AgentEvent]:
        """Derived reducer view; full request archives stay in normal audit reads."""
        statement = (
            select(*_state_projection_columns())
            .where(agent_events.c.run_id == str(run_id), agent_events.c.sequence > after_sequence)
            .order_by(agent_events.c.sequence)
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
            return await load_event_rows(connection, rows)

    async def load_conversation(self, conversation_id: UUID) -> list[AgentEvent]:
        """读取会话内全部 Run 事件, 具体语义顺序由 parent_run_id 投影。

        SQL 的排序只提供稳定返回结果, 不代表会话因果顺序; 不同 Run 的时钟可能相同或漂移,
        所以 ``reduce_conversation`` 会再次按父子链排序并检查分叉、断链和环。
        """

        statement = (
            select(agent_events)
            .where(agent_events.c.conversation_id == str(conversation_id))
            .order_by(agent_events.c.occurred_at, agent_events.c.run_id, agent_events.c.sequence)
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
            return await load_event_rows(connection, rows)

    async def load_all(self) -> list[AgentEvent]:
        """读取全部事实供可丢弃投影显式重建。"""

        statement = select(agent_events).order_by(agent_events.c.run_id, agent_events.c.sequence)
        async with self.engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
            return await load_event_rows(connection, rows)

    async def load_conversation_for_state(self, conversation_id: UUID) -> list[AgentEvent]:
        statement = (
            select(*_state_projection_columns())
            .where(agent_events.c.conversation_id == str(conversation_id))
            .order_by(agent_events.c.occurred_at, agent_events.c.run_id, agent_events.c.sequence)
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(statement)).mappings().all()
            return await load_event_rows(connection, rows)

    async def close(self) -> None:
        await self.engine.dispose()


async def load_event_rows(connection: AsyncConnection, rows: Any) -> list[AgentEvent]:
    """Resolve page slices even when a cursor or a follow-up omits the source run."""
    events = [row_to_event(row) for row in rows]
    needed = {key for event in events if (key := source_id(event))}
    if not needed:
        return events
    sources = {str(e.id): e for e in events if str(e.id) in needed}
    missing = list(needed - sources.keys())
    for start in range(0, len(missing), 500):
        stmt = select(agent_events).where(agent_events.c.id.in_(missing[start : start + 500]))
        for row in (await connection.execute(stmt)).mappings():
            sources[str(row["id"])] = row_to_event(row)
    return unpack_pages(events, sources)


def _state_projection_columns() -> list[ColumnElement[Any]]:
    # Typed JSON CASE is portable to both SQLite and PostgreSQL. Avoid loading
    # an archive into Python merely to discard it after decoding.
    empty: dict[str, Any] = {}
    payload = case(
        (agent_events.c.type == EventType.MODEL_STARTED.value, literal(empty, type_=JSON)),
        else_=agent_events.c.payload,
    ).label("payload")
    columns: list[ColumnElement[Any]] = [
        column for column in agent_events.c if column.name != "payload"
    ]
    return [*columns, payload]


def _as_datetime(value: datetime | str) -> datetime:
    """兼容不同数据库驱动返回 datetime 或 ISO 字符串."""

    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


def row_to_event(row: Any) -> AgentEvent:
    return AgentEvent(
        id=row["id"],
        run_id=row["run_id"],
        conversation_id=row["conversation_id"],
        parent_run_id=row["parent_run_id"],
        parent_event_id=row["parent_event_id"],
        model_call_id=row["model_call_id"],
        approval_id=row["approval_id"],
        artifact_id=row["artifact_id"],
        sequence=row["sequence"],
        type=row["type"],
        sensitivity=row["sensitivity"],
        payload=row["payload"],
        occurred_at=_as_datetime(row["occurred_at"]),
        schema_version=row["schema_version"],
    )
