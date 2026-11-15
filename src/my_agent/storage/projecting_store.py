"""给事实 EventStore 增加投影、指标、审计和观测能力的装饰器。

组合根中的实际结构是:
``AgentLoop -> ProjectingEventStore -> SqlAlchemyEventStore``。

写入时必须严格遵守以下顺序:

1. 调用底层 ``source.append``, 在数据库中提交不可变事实;
2. 根据已提交事件更新 Metrics 和 Audit;
3. 尝试把事件应用到查询 Projection;
4. 即使投影失败, 也返回已经成功持久化的事实并把投影标记为 dirty。

不能在第 3 步失败后重试第 1 步, 否则同一业务动作可能产生重复事实。查询投影只是可删除、
可重建的加速结构, EventStore 才是系统恢复和审计的事实源。
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any
from uuid import UUID

from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.observability.audit import AuditSink, NoopAuditSink
from my_agent.observability.event_metrics import EventMetricProjector
from my_agent.observability.protocol import NoopObservability, Observability
from my_agent.observability.semantics import (
    PROJECTION_APPLY_SPAN,
    PROJECTION_EVENT_COUNT,
    PROJECTION_EVENT_TYPE,
    PROJECTION_REBUILD_SPAN,
    RUN_ID,
    STORAGE_EVENT_COUNT,
    STORAGE_OPERATION,
    STORAGE_SPAN,
)
from my_agent.storage.projection_protocol import (
    IncrementalProjectionReader,
    ProjectionStatus,
    ProjectionStore,
)
from my_agent.storage.protocol import EventStore
from my_agent.storage.state_view import read_conversation_state_events, read_run_state_events


class ProjectingEventStore:
    """实现 EventStore 协议, 同时维护一组可丢弃的事件副作用投影。"""

    def __init__(
        self,
        source: EventStore,
        projections: ProjectionStore,
        observability: Observability | None = None,
        audit: AuditSink | None = None,
    ) -> None:
        self._source = source
        self._projections = projections
        self._status = ProjectionStatus()
        self._observability = observability or NoopObservability()
        self._event_metrics = EventMetricProjector(self._observability)
        self._audit = audit or NoopAuditSink()

    @property
    def projection_status(self) -> ProjectionStatus:
        """返回状态副本, 避免调用方修改装饰器内部的 dirty 标记。"""

        return self._status.model_copy()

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
        """先原子追加事实, 再尽力更新指标、审计与查询投影。

        所有关联 ID、敏感级别和 expected_sequence 都原样传给底层事实库。本装饰器不重新
        解释并发规则, 也不自行创建 AgentEvent。
        """

        # STORAGE_SPAN 只包住事实库 append; 这样延迟指标不会把后续投影时间算进数据库写入。
        with self._observability.start_span(
            STORAGE_SPAN,
            {RUN_ID: str(run_id), STORAGE_OPERATION: "append"},
        ) as span:
            event = await self._source.append(
                run_id,
                event_type,
                payload,
                expected_sequence=expected_sequence,
                conversation_id=conversation_id,
                parent_run_id=parent_run_id,
                parent_event_id=parent_event_id,
                model_call_id=model_call_id,
                approval_id=approval_id,
                artifact_id=artifact_id,
                sensitivity=sensitivity,
            )
            span.set_attribute(STORAGE_EVENT_COUNT, 1)
        # 此处开始 event 已经提交。Metrics 和审计只是事实事件的可丢弃派生结果;
        # 任何失败都不能回到上面重试 append。
        self._event_metrics.record(event)
        with suppress(Exception):
            self._audit.record(event)
        with self._observability.start_span(
            PROJECTION_APPLY_SPAN,
            {RUN_ID: str(run_id), PROJECTION_EVENT_TYPE: event.type.value},
        ) as span:
            try:
                await self._projections.apply(event)
            except Exception as error:
                # 单事件投影失败不影响主写路径, 但 dirty 会提醒运维或下次启动执行全量重建。
                span.set_error(type(error).__name__)
                self._status = ProjectionStatus(dirty=True, last_error_type=type(error).__name__)
        return event

    async def rebuild_projections(self) -> None:
        """从全部事实事件清空并重建查询投影。

        显式维修或验证时调用。正常启动使用增量同步。重建失败会向上抛出, 避免应用带着
        已知错误的查询视图启动。
        """

        with self._observability.start_span(
            STORAGE_SPAN, {STORAGE_OPERATION: "load_all_for_rebuild"}
        ) as storage_span:
            events = await self._source.load_all()
            storage_span.set_attribute(STORAGE_EVENT_COUNT, len(events))
        with self._observability.start_span(
            PROJECTION_REBUILD_SPAN, {PROJECTION_EVENT_COUNT: len(events)}
        ) as span:
            try:
                await self._projections.rebuild(events)
            except Exception as error:
                span.set_error(type(error).__name__)
                self._status = ProjectionStatus(dirty=True, last_error_type=type(error).__name__)
                raise
            self._status = ProjectionStatus()

    async def synchronize_projections(self) -> None:
        """按事实顺序幂等追赶投影, 不先清空共享查询表。

        默认系统库会被多个工作区进程共用。启动时若执行 destructive rebuild, 两个进程可能
        互相删除正在使用的投影; 逐事件 apply 依赖持久化 cursor 跳过已覆盖事实, 并补齐上次
        投影失败后尚未应用的尾部。显式维修和测试仍可调用 ``rebuild_projections``。
        """

        with self._observability.start_span(
            STORAGE_SPAN, {STORAGE_OPERATION: "load_pending_for_synchronize"}
        ) as storage_span:
            if isinstance(self._projections, IncrementalProjectionReader):
                events = await self._projections.load_pending_events()
            else:
                events = await self._source.load_all()
            storage_span.set_attribute(STORAGE_EVENT_COUNT, len(events))
        with self._observability.start_span(
            PROJECTION_REBUILD_SPAN, {PROJECTION_EVENT_COUNT: len(events)}
        ) as span:
            try:
                for event in sorted(events, key=lambda item: (str(item.run_id), item.sequence)):
                    await self._projections.apply(event)
            except Exception as error:
                span.set_error(type(error).__name__)
                self._status = ProjectionStatus(
                    dirty=True,
                    last_error_type=type(error).__name__,
                )
                raise
            self._status = ProjectionStatus()

    async def load(self, run_id: UUID) -> list[AgentEvent]:
        """从事实库读取单 Run 完整事件; 不会从查询投影反向拼装。"""

        with self._observability.start_span(
            STORAGE_SPAN, {RUN_ID: str(run_id), STORAGE_OPERATION: "load_run"}
        ) as span:
            events = await self._source.load(run_id)
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def load_after(self, run_id: UUID, sequence: int) -> list[AgentEvent]:
        with self._observability.start_span(
            STORAGE_SPAN, {RUN_ID: str(run_id), STORAGE_OPERATION: "load_after"}
        ) as span:
            events = await self._source.load_after(run_id, sequence)
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def load_latest(self, run_id: UUID) -> AgentEvent | None:
        with self._observability.start_span(
            STORAGE_SPAN, {RUN_ID: str(run_id), STORAGE_OPERATION: "load_latest"}
        ) as span:
            event = await self._source.load_latest(run_id)
            span.set_attribute(STORAGE_EVENT_COUNT, int(event is not None))
            return event

    async def load_for_state(
        self,
        run_id: UUID,
        *,
        after_sequence: int = 0,
    ) -> list[AgentEvent]:
        operation = "load_after" if after_sequence else "load_run"
        with self._observability.start_span(
            STORAGE_SPAN,
            {RUN_ID: str(run_id), STORAGE_OPERATION: operation, "storage.view": "runtime_state"},
        ) as span:
            events = await read_run_state_events(
                self._source,
                run_id,
                after_sequence=after_sequence,
            )
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def load_conversation_for_state(self, conversation_id: UUID) -> list[AgentEvent]:
        with self._observability.start_span(
            STORAGE_SPAN,
            {STORAGE_OPERATION: "load_conversation", "storage.view": "runtime_state"},
        ) as span:
            events = await read_conversation_state_events(self._source, conversation_id)
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def load_conversation(self, conversation_id: UUID) -> list[AgentEvent]:
        """读取会话全部事实, 父子 Run 的确定顺序由 reducer 负责重建。"""

        with self._observability.start_span(
            STORAGE_SPAN, {STORAGE_OPERATION: "load_conversation"}
        ) as span:
            events = await self._source.load_conversation(conversation_id)
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def load_all(self) -> list[AgentEvent]:
        with self._observability.start_span(STORAGE_SPAN, {STORAGE_OPERATION: "load_all"}) as span:
            events = await self._source.load_all()
            span.set_attribute(STORAGE_EVENT_COUNT, len(events))
            return events

    async def close(self) -> None:
        with self._observability.start_span(STORAGE_SPAN, {STORAGE_OPERATION: "close"}):
            await self._source.close()
