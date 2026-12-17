"""面向 CLI 和 HTTP 的应用用例层。

阅读位置:
``CLI / HTTP / 验收脚本 -> AgentService -> AgentLoop -> EventStore``。

这一层刻意保持很薄, 主要解决“调用方希望等待一个完整结果, 而 Runtime 返回异步事件流”
之间的接口差异:

* ``start``、``follow_up``、``retry`` 等方法消费 Runtime 产生的全部事件;
* 事件流结束后, 再从 EventStore 读取事实并通过 reducer 重建最终视图;
* 不缓存 RunState, 也不自行判断模型、权限、预算或数据库行为;
* 因此 HTTP、CLI 和本地验收脚本可以共享同一套执行语义。

如果要理解某个事件为什么产生, 继续读 ``runtime.loop.AgentLoop``; 如果要理解事件如何变成
``RunState`` 或 ``ConversationProjection``, 读 ``runtime.reducer``。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel

from my_agent.application.workspace import workspace_binding_key
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import (
    ApprovalDecision,
    ApprovalScope,
    ConversationProjection,
    ConversationToolGrant,
    RunBudget,
    RunState,
    SessionPermissionLevel,
)
from my_agent.runtime.protocol import AgentRuntime
from my_agent.runtime.reducer import reduce_conversation, reduce_run
from my_agent.storage.protocol import EventStore


class RunView(BaseModel):
    """一次 Run 的对外视图。

    ``state`` 是 reducer 根据事件现场计算出的便捷状态; ``events`` 是不可变事实证据。
    两者同时返回, 既方便业务方读取结果, 也方便调试者追踪状态为何会变成当前值。
    """

    state: RunState
    events: list[AgentEvent]


class ConversationView(BaseModel):
    """整个连续会话的对外视图。

    ``conversation`` 包含按父子 Run 链排序后的运行和可见消息; ``events`` 保留这些投影所依据
    的原始事实。撤销只改变前者的可见性, 不会删除后者。
    """

    conversation: ConversationProjection
    events: list[AgentEvent]


class ConversationSummary(BaseModel):
    """由事实事件现场重建的本地会话列表项。"""

    conversation_id: UUID
    latest_run_id: UUID
    status: str
    model: str
    workspace_path: str
    workspace_key: str = ""
    workspace_root: str = ""
    message_count: int
    preview: str


class AgentService:
    """把异步事件流收集成适合普通请求/响应接口的视图。

    AgentLoop 使用 ``AsyncIterator[AgentEvent]``, 便于 SSE/WebSocket 边运行边推送;
    普通 HTTP 和脚本则通常希望 ``await`` 后直接拿最终结果。AgentService 负责消费事件流并
    在结束后调用 ``get``, 但不会复制 AgentLoop 的状态机逻辑。
    """

    def __init__(self, runtime: AgentRuntime, event_store: EventStore) -> None:
        self._runtime = runtime
        self._event_store = event_store

    async def start(
        self,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
        workspace: Path | None = None,
    ) -> RunView:
        """启动根 Run, 等待运行到完成、失败或暂停, 再返回重建后的视图。

        循环里的 ``run_id`` 取自 Runtime 发出的事件, 而不是在应用层预先生成。这样 ID 的
        所有权仍归 Runtime, 应用层只负责确认至少产生过一条事件。
        """

        run_id: UUID | None = None
        async for event in self.stream_start(
            user_input,
            model=model,
            instructions=instructions,
            budget=budget,
            workspace=workspace,
        ):
            run_id = event.run_id
        if run_id is None:
            raise RuntimeError("Runtime emitted no events.")
        return await self.get(run_id)

    def stream_start(
        self,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
        workspace: Path | None = None,
        permission_level: SessionPermissionLevel = SessionPermissionLevel.DEFAULT,
    ) -> AsyncIterator[AgentEvent]:
        """把 Runtime 事件流原样暴露给交互 adapter, 不复制状态机。"""

        return self._runtime.start(
            user_input,
            model=model,
            instructions=instructions,
            budget=budget,
            workspace=workspace,
            permission_level=permission_level,
        )

    async def resume(
        self,
        run_id: UUID,
        decision: ApprovalDecision,
        *,
        action_digest: str | None = None,
        scope: ApprovalScope = ApprovalScope.ONCE,
        denial_reason: str | None = None,
    ) -> RunView:
        """提交审批决定并返回恢复后的最新视图."""

        async for _ in self.stream_resume(
            run_id,
            decision,
            action_digest=action_digest,
            scope=scope,
            denial_reason=denial_reason,
        ):
            pass
        return await self.get(run_id)

    def stream_resume(
        self,
        run_id: UUID,
        decision: ApprovalDecision,
        *,
        action_digest: str | None = None,
        scope: ApprovalScope = ApprovalScope.ONCE,
        denial_reason: str | None = None,
    ) -> AsyncIterator[AgentEvent]:
        if denial_reason is not None:
            return self._runtime.resume(
                run_id,
                decision,
                action_digest=action_digest,
                scope=scope,
                denial_reason=denial_reason,
            )
        return self._runtime.resume(
            run_id,
            decision,
            action_digest=action_digest,
            scope=scope,
        )

    async def continue_human(self, run_id: UUID) -> RunView:
        async for _ in self._runtime.continue_human(run_id):
            pass
        return await self.get(run_id)

    async def recover(self, run_id: UUID) -> RunView:
        """从事件事实源继续一个非终态 run."""

        async for _ in self._runtime.recover(run_id):
            pass
        return await self.get(run_id)

    def stream_recover(self, run_id: UUID) -> AsyncIterator[AgentEvent]:
        return self._runtime.recover(run_id)

    async def cancel(self, run_id: UUID) -> RunView:
        """请求取消并返回由 run.cancelled 重建的终态视图."""

        await self._runtime.cancel(run_id)
        return await self.get(run_id)

    async def steer(self, run_id: UUID, user_input: str) -> AgentEvent:
        """向活动 Run 追加持久 Steering 请求, 不在应用层保存队列。"""

        return await self._runtime.steer(run_id, user_input)

    async def retry(self, run_id: UUID) -> RunView:
        """以新 Run 重试最新终态任务, 保留原 Run 的不可变事实。

        Runtime 返回的是新 Run 的事件, 因此这里从最后一条事件取得 ``new_run_id``, 再读取
        新事件流重建状态。源 Run 不会被覆盖, 也不会复用原来的模型调用 ID。
        """

        new_run_id: UUID | None = None
        async for event in self._runtime.retry(run_id):
            new_run_id = event.run_id
        if new_run_id is None:
            raise RuntimeError("Runtime emitted no retry events.")
        return await self.get(new_run_id)

    def stream_retry(self, run_id: UUID) -> AsyncIterator[AgentEvent]:
        return self._runtime.retry(run_id)

    async def undo(self, conversation_id: UUID) -> ConversationView:
        """追加上下文撤销控制 Run, 并返回重建后的 Conversation。

        Undo 是“后续组装上下文时忽略目标 Run”, 不是数据库回滚。消费控制 Run 的事件后必须
        重建整个会话, 才能看到目标消息从可见上下文中消失、原始事件仍然存在的效果。
        """

        emitted = False
        async for _ in self._runtime.undo(conversation_id):
            emitted = True
        if not emitted:
            raise RuntimeError("Runtime emitted no undo events.")
        return await self.get_conversation(conversation_id)

    async def set_session_permission(
        self,
        conversation_id: UUID,
        level: SessionPermissionLevel,
    ) -> ConversationView:
        async for _ in self._runtime.set_session_permission(conversation_id, level):
            pass
        return await self.get_conversation(conversation_id)

    async def revoke_authorization(
        self, conversation_id: UUID, grant_event_id: UUID
    ) -> ConversationView:
        """追加授权撤销事实并返回重建后的 Conversation。"""

        emitted = False
        async for _ in self._runtime.revoke_authorization(conversation_id, grant_event_id):
            emitted = True
        if not emitted:
            raise RuntimeError("Runtime emitted no authorization revocation events.")
        return await self.get_conversation(conversation_id)

    async def compact(self, conversation_id: UUID) -> ConversationView:
        """追加一次显式会话压缩控制 Run, 不改写或嵌套已有摘要。"""

        emitted = False
        async for _ in self.stream_compact(conversation_id):
            emitted = True
        if not emitted:
            raise RuntimeError("Runtime emitted no compaction events.")
        return await self.get_conversation(conversation_id)

    def stream_compact(self, conversation_id: UUID) -> AsyncIterator[AgentEvent]:
        return self._runtime.compact(conversation_id)

    async def follow_up(
        self,
        conversation_id: UUID,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
    ) -> RunView:
        """向已有 Conversation 追加用户消息, 并返回新 Run 的视图。

        一条用户追问对应一个全新的 Run。Runtime 会把该 Run 的 ``parent_run_id`` 指向会话
        当前末尾 Run, 再从历史会话中选择摘要和近期原始消息作为模型上下文。
        """

        run_id: UUID | None = None
        async for event in self.stream_follow_up(
            conversation_id,
            user_input,
            model=model,
            instructions=instructions,
            budget=budget,
        ):
            run_id = event.run_id
        if run_id is None:
            raise RuntimeError("Runtime emitted no events.")
        return await self.get(run_id)

    def stream_follow_up(
        self,
        conversation_id: UUID,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
    ) -> AsyncIterator[AgentEvent]:
        return self._runtime.follow_up(
            conversation_id,
            user_input,
            model=model,
            instructions=instructions,
            budget=budget,
        )

    async def list_conversations(
        self, *, workspace: Path | None = None
    ) -> list[ConversationSummary]:
        """从 append-only 事件分组重建会话列表, 最新会话排在前面。

        默认返回系统库中的全部会话。传入 ``workspace`` 时只保留绑定到该根目录的会话.
        """

        events = await self._event_store.load_all()
        conversation_ids = {
            event.resolved_conversation_id
            for event in events
            if event.type == EventType.RUN_STARTED
        }
        run_ids = {event.run_id for event in events if event.type == EventType.RUN_STARTED}
        summaries: list[tuple[datetime, ConversationSummary]] = []
        for conversation_id in conversation_ids:
            conversation_events = [
                event
                for event in events
                if event.resolved_conversation_id == conversation_id and event.run_id in run_ids
            ]
            if not conversation_events:
                continue
            try:
                projection = reduce_conversation(
                    conversation_events, conversation_id=conversation_id
                )
            except (KeyError, ValueError):
                continue
            latest = projection.latest_run
            preview = next(
                (
                    message.content
                    for message in reversed(projection.messages)
                    if message.role == "user"
                ),
                "",
            )
            latest_event = max(
                conversation_events,
                key=lambda event: (event.occurred_at, event.sequence),
            )
            summary = ConversationSummary(
                conversation_id=conversation_id,
                latest_run_id=latest.run_id,
                status=latest.status.value,
                model=latest.model,
                workspace_path=latest.workspace_path,
                workspace_key=latest.workspace_key,
                workspace_root=latest.workspace_root,
                message_count=len(projection.messages),
                preview=preview[:120],
            )
            if workspace is not None and summary.workspace_key != workspace_binding_key(workspace):
                continue
            summaries.append((latest_event.occurred_at, summary))
        return [item for _, item in sorted(summaries, key=lambda pair: pair[0], reverse=True)]

    async def list_authorizations(self, conversation_id: UUID) -> list[ConversationToolGrant]:
        """从会话事实重建有效授权, 与 Runtime 的权限判断使用相同投影。"""

        view = await self.get_conversation(conversation_id)
        return view.conversation.tool_grants

    async def get(self, run_id: UUID) -> RunView:
        """读取事件并现场重放状态, 不读取另一份可能过期的状态记录。

        EventStore 是事实源; RunState 只是 ``reduce_run`` 的计算结果。即使内存状态丢失或
        进程重启, 只要事件完整, 同一事件序列就必须得到相同结果。
        """

        events = await self._event_store.load(run_id)
        if not events:
            raise KeyError(f"Run {run_id} was not found.")
        return RunView(state=reduce_run(events), events=events)

    async def get_conversation(self, conversation_id: UUID) -> ConversationView:
        """读取并重放整个 Conversation, 不依赖独立会话状态表。

        数据库返回顺序可能受时间戳或不同 Run 影响, 所以先由 ``reduce_conversation`` 根据
        ``parent_run_id`` 建立确定顺序, 再按照投影后的 Run 顺序整理证据事件。
        """

        events = await self._event_store.load_conversation(conversation_id)
        if not events:
            raise KeyError(f"Conversation {conversation_id} was not found.")
        conversation = reduce_conversation(events, conversation_id=conversation_id)
        by_run: dict[UUID, list[AgentEvent]] = {}
        for event in events:
            by_run.setdefault(event.run_id, []).append(event)
        ordered_events = [
            event
            for run in conversation.runs
            for event in sorted(by_run[run.run_id], key=lambda item: item.sequence)
        ]
        return ConversationView(
            conversation=conversation,
            events=ordered_events,
        )
