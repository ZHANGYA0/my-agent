"""面向 CLI 和 HTTP 的应用用例层.

这里负责编排 Runtime 与 EventStore, 但不包含模型、权限或数据库细节.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel

from my_agent.domain.events import AgentEvent
from my_agent.domain.models import ApprovalDecision, RunState
from my_agent.runtime.protocol import AgentRuntime
from my_agent.runtime.reducer import reduce_events
from my_agent.storage.protocol import EventStore


class RunView(BaseModel):
    """一次 API/CLI 查询返回的当前状态和完整证据事件."""

    state: RunState
    events: list[AgentEvent]


class AgentService:
    """把异步事件流收集成适合普通请求/响应接口的 RunView."""

    def __init__(self, runtime: AgentRuntime, event_store: EventStore) -> None:
        self._runtime = runtime
        self._event_store = event_store

    async def start(self, user_input: str, *, model: str, instructions: str) -> RunView:
        """启动 run, 等待其完成、失败或暂停后返回当前视图."""

        run_id: UUID | None = None
        async for event in self._runtime.start(user_input, model=model, instructions=instructions):
            run_id = event.run_id
        if run_id is None:
            raise RuntimeError("Runtime emitted no events.")
        return await self.get(run_id)

    async def resume(self, run_id: UUID, decision: ApprovalDecision) -> RunView:
        """提交审批决定并返回恢复后的最新视图."""

        async for _ in self._runtime.resume(run_id, decision):
            pass
        return await self.get(run_id)

    async def recover(self, run_id: UUID) -> RunView:
        """从事件事实源继续一个非终态 run."""

        async for _ in self._runtime.recover(run_id):
            pass
        return await self.get(run_id)

    async def get(self, run_id: UUID) -> RunView:
        """读取事件并现场重放状态, 不读取另一份可能过期的状态记录."""

        events = await self._event_store.load(run_id)
        if not events:
            raise KeyError(f"Run {run_id} was not found.")
        return RunView(state=reduce_events(events), events=events)
