"""面向 CLI 和 HTTP 的应用用例层.

这里负责编排 Runtime 与 EventStore, 但不包含模型、权限或数据库细节.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel

from my_agent.domain.events import AgentEvent
from my_agent.domain.models import (
    ApprovalDecision,
    ApprovalScope,
    ConversationProjection,
    RunBudget,
    RunState,
)
from my_agent.runtime.protocol import AgentRuntime
from my_agent.runtime.reducer import reduce_conversation, reduce_events
from my_agent.storage.protocol import EventStore


class RunView(BaseModel):
    """一次 API/CLI 查询返回的当前状态和完整证据事件."""

    state: RunState
    events: list[AgentEvent]


class ConversationView(BaseModel):
    """从 AgentEvent 即时重建的连续会话及完整证据。"""

    conversation: ConversationProjection
    events: list[AgentEvent]


class AgentService:
    """把异步事件流收集成适合普通请求/响应接口的 RunView."""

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
    ) -> RunView:
        """启动 run, 等待其完成、失败或暂停后返回当前视图."""

        run_id: UUID | None = None
        async for event in self._runtime.start(
            user_input, model=model, instructions=instructions, budget=budget
        ):
            run_id = event.run_id
        if run_id is None:
            raise RuntimeError("Runtime emitted no events.")
        return await self.get(run_id)

    async def resume(
        self,
        run_id: UUID,
        decision: ApprovalDecision,
        *,
        action_digest: str | None = None,
        scope: ApprovalScope = ApprovalScope.ONCE,
    ) -> RunView:
        """提交审批决定并返回恢复后的最新视图."""

        async for _ in self._runtime.resume(
            run_id,
            decision,
            action_digest=action_digest,
            scope=scope,
        ):
            pass
        return await self.get(run_id)

    async def recover(self, run_id: UUID) -> RunView:
        """从事件事实源继续一个非终态 run."""

        async for _ in self._runtime.recover(run_id):
            pass
        return await self.get(run_id)

    async def cancel(self, run_id: UUID) -> RunView:
        """请求取消并返回由 run.cancelled 重建的终态视图."""

        await self._runtime.cancel(run_id)
        return await self.get(run_id)

    async def steer(self, run_id: UUID, user_input: str) -> AgentEvent:
        """向活动 Run 追加持久 Steering 请求, 不在应用层保存队列。"""

        return await self._runtime.steer(run_id, user_input)

    async def retry(self, run_id: UUID) -> RunView:
        """以新 Run 重试最新终态任务, 保留原 Run 的不可变事实。"""

        new_run_id: UUID | None = None
        async for event in self._runtime.retry(run_id):
            new_run_id = event.run_id
        if new_run_id is None:
            raise RuntimeError("Runtime emitted no retry events.")
        return await self.get(new_run_id)

    async def undo(self, conversation_id: UUID) -> ConversationView:
        """追加上下文撤销控制 Run, 并返回重建后的 Conversation。"""

        emitted = False
        async for _ in self._runtime.undo(conversation_id):
            emitted = True
        if not emitted:
            raise RuntimeError("Runtime emitted no undo events.")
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

    async def follow_up(
        self,
        conversation_id: UUID,
        user_input: str,
        *,
        model: str,
        instructions: str,
        budget: RunBudget | None = None,
    ) -> RunView:
        """向已有 Conversation 追加用户消息, 返回新 Run 的视图."""

        run_id: UUID | None = None
        async for event in self._runtime.follow_up(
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

    async def get(self, run_id: UUID) -> RunView:
        """读取事件并现场重放状态, 不读取另一份可能过期的状态记录."""

        events = await self._event_store.load(run_id)
        if not events:
            raise KeyError(f"Run {run_id} was not found.")
        return RunView(state=reduce_events(events), events=events)

    async def get_conversation(self, conversation_id: UUID) -> ConversationView:
        """读取并重放一个 Conversation, 不依赖独立会话状态表."""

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
