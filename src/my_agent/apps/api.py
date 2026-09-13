"""前后端分离的 FastAPI 边界.

HTTP 层只负责输入校验、状态码和序列化. Agent 行为由 Application Service 和 Runtime 决定.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from my_agent.application.service import AgentService, ConversationView, RunView
from my_agent.composition.bootstrap import RuntimeContainer, build_container
from my_agent.composition.settings import Settings
from my_agent.domain.events import AgentEvent
from my_agent.domain.models import ApprovalDecision
from my_agent.storage.protocol import ConcurrencyError


class StartRunRequest(BaseModel):
    """创建 run 的公开请求体; model 和 instructions 可按请求覆盖默认值."""

    input: str
    model: str | None = None
    instructions: str | None = None


class ResumeRunRequest(BaseModel):
    """人工审批请求体."""

    decision: ApprovalDecision


class FollowUpRequest(BaseModel):
    """向会话追加一条消息; 模型和指令只影响新 Run."""

    input: str
    model: str | None = None
    instructions: str | None = None


class SteerRunRequest(BaseModel):
    """向活动 Run 排队一条下一安全点纠偏。"""

    input: str


def create_app(settings: Settings | None = None) -> FastAPI:
    """创建可测试的 FastAPI 实例, 测试可注入独立 Settings."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
        # 依赖随应用生命周期创建和释放, 避免数据库连接泄漏.
        container = await build_container(settings)
        application.state.container = container
        try:
            yield
        finally:
            await container.close()

    application = FastAPI(
        title="My Agent Runtime",
        version="0.2.0",
        description="Transparent event-driven Agent Runtime API.",
        lifespan=lifespan,
    )

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.post("/v1/runs", response_model=RunView)
    async def start_run(
        body: StartRunRequest,
        container: Annotated[RuntimeContainer, Depends(_container)],
    ) -> RunView:
        # 普通接口等待当前 run 到达完成、失败或暂停后返回完整 RunView.
        return await container.service.start(
            body.input,
            model=body.model or container.settings.resolved_model,
            instructions=body.instructions or container.settings.instructions,
        )

    @application.post("/v1/runs/stream")
    async def stream_run(
        body: StartRunRequest,
        container: Annotated[RuntimeContainer, Depends(_container)],
    ) -> StreamingResponse:
        async def generate() -> AsyncIterator[str]:
            # 一行一个 JSON 事件, 浏览器或桌面前端可以边执行边渲染时间线.
            async for event in container.runtime.start(
                body.input,
                model=body.model or container.settings.resolved_model,
                instructions=body.instructions or container.settings.instructions,
            ):
                yield event.model_dump_json() + "\n"

        return StreamingResponse(generate(), media_type="application/x-ndjson")

    @application.post("/v1/runs/sse")
    async def stream_run_sse(
        body: StartRunRequest,
        container: Annotated[RuntimeContainer, Depends(_container)],
    ) -> StreamingResponse:
        async def generate() -> AsyncIterator[str]:
            async for event in container.runtime.start(
                body.input,
                model=body.model or container.settings.resolved_model,
                instructions=body.instructions or container.settings.instructions,
            ):
                yield _format_sse(event)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @application.get("/v1/runs/{run_id}", response_model=RunView)
    async def get_run(
        run_id: UUID,
        service: Annotated[AgentService, Depends(_service)],
    ) -> RunView:
        try:
            return await service.get(run_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.post("/v1/runs/{run_id}/resume", response_model=RunView)
    async def resume_run(
        run_id: UUID,
        body: ResumeRunRequest,
        service: Annotated[AgentService, Depends(_service)],
    ) -> RunView:
        try:
            return await service.resume(run_id, body.decision)
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.post("/v1/runs/{run_id}/recover", response_model=RunView)
    async def recover_run(
        run_id: UUID,
        service: Annotated[AgentService, Depends(_service)],
    ) -> RunView:
        try:
            return await service.recover(run_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (ConcurrencyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.post("/v1/runs/{run_id}/cancel", response_model=RunView)
    async def cancel_run(
        run_id: UUID,
        service: Annotated[AgentService, Depends(_service)],
    ) -> RunView:
        try:
            return await service.cancel(run_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (ConcurrencyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.post("/v1/runs/{run_id}/steer", response_model=AgentEvent)
    async def steer_run(
        run_id: UUID,
        body: SteerRunRequest,
        service: Annotated[AgentService, Depends(_service)],
    ) -> AgentEvent:
        try:
            return await service.steer(run_id, body.input)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (ConcurrencyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.post("/v1/runs/{run_id}/retry", response_model=RunView)
    async def retry_run(
        run_id: UUID,
        service: Annotated[AgentService, Depends(_service)],
    ) -> RunView:
        try:
            return await service.retry(run_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (ConcurrencyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.get("/v1/conversations/{conversation_id}", response_model=ConversationView)
    async def get_conversation(
        conversation_id: UUID,
        service: Annotated[AgentService, Depends(_service)],
    ) -> ConversationView:
        try:
            return await service.get_conversation(conversation_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.post(
        "/v1/conversations/{conversation_id}/undo", response_model=ConversationView
    )
    async def undo_conversation(
        conversation_id: UUID,
        service: Annotated[AgentService, Depends(_service)],
    ) -> ConversationView:
        try:
            return await service.undo(conversation_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (ConcurrencyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.post("/v1/conversations/{conversation_id}/messages", response_model=RunView)
    async def follow_up(
        conversation_id: UUID,
        body: FollowUpRequest,
        container: Annotated[RuntimeContainer, Depends(_container)],
    ) -> RunView:
        try:
            return await container.service.follow_up(
                conversation_id,
                body.input,
                model=body.model or container.settings.resolved_model,
                instructions=body.instructions or container.settings.instructions,
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (ConcurrencyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.post("/v1/conversations/{conversation_id}/messages/sse")
    async def follow_up_sse(
        conversation_id: UUID,
        body: FollowUpRequest,
        container: Annotated[RuntimeContainer, Depends(_container)],
    ) -> StreamingResponse:
        events = container.runtime.follow_up(
            conversation_id,
            body.input,
            model=body.model or container.settings.resolved_model,
            instructions=body.instructions or container.settings.instructions,
        )
        try:
            first_event = await anext(events)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (ConcurrencyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except StopAsyncIteration as error:
            raise HTTPException(status_code=500, detail="Runtime emitted no events.") from error

        async def generate() -> AsyncIterator[str]:
            yield _format_sse(first_event)
            async for event in events:
                yield _format_sse(event)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return application


def _container(request: Request) -> RuntimeContainer:
    """从应用生命周期状态中取得共享组合根."""

    return request.app.state.container


def _service(request: Request) -> AgentService:
    """FastAPI dependency, 隐藏容器中的其他基础设施对象."""

    return _container(request).service


def _format_sse(event: AgentEvent) -> str:
    """把稳定 AgentEvent 编码成标准 SSE frame。"""

    return (
        f"id: {event.id}\n"
        f"event: {event.type.value}\n"
        f"data: {event.model_dump_json()}\n\n"
    )


app = create_app()
