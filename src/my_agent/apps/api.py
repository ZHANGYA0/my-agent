"""前后端分离的 FastAPI 边界。

本层只负责协议适配: 输入校验、认证、状态码、错误信封、序列化, 以及 HTTP/SSE/WebSocket
连接生命周期。Agent 行为由 Application Service 和 Runtime 决定。

三种主要调用方式:

* 普通 HTTP 调用 ``AgentService``, 等待事件流结束后返回 RunView;
* SSE 直接迭代 ``AgentLoop``, 把每条 AgentEvent 编码成标准 SSE frame;
* WebSocket 一边运行流式操作, 一边继续接收 steer/cancel 控制命令。

无论入口是哪一种, 都不会在 API 层维护旁路 RunState; 最终事实统一写入同一个 EventStore。
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import sqlite3
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Generator, Mapping
from contextlib import asynccontextmanager, contextmanager, suppress
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import (
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from opentelemetry.context import attach, detach
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.base import RequestResponseEndpoint
from starlette.staticfiles import StaticFiles

from my_agent.application.service import (
    AgentService,
    ConversationSummary,
    ConversationView,
    RunView,
)
from my_agent.artifacts.local import LocalArtifactStore
from my_agent.artifacts.models import ArtifactMetadata, ArtifactPreview
from my_agent.artifacts.service import ArtifactAccessError, ArtifactService
from my_agent.composition.bootstrap import ApplicationComponents, build_container
from my_agent.composition.settings import Settings
from my_agent.context.instructions import InstructionLoadError
from my_agent.domain.events import (
    CURRENT_EVENT_SCHEMA_VERSION,
    MINIMUM_READABLE_EVENT_SCHEMA_VERSION,
    AgentEvent,
    SensitivityLevel,
)
from my_agent.domain.models import (
    ApprovalDecision,
    ApprovalScope,
    ModelPricing,
    ModelProviderCapabilities,
    RunBudget,
)
from my_agent.observability.gaia_records import GaiaRecordArchive
from my_agent.observability.recent import ObservabilitySnapshot
from my_agent.observability.semantics import (
    API_AUTH_CONFIGURED,
    API_REQUEST_SPAN,
    CONVERSATION_ID,
    HTTP_REQUEST_METHOD,
    HTTP_RESPONSE_STATUS_CODE,
    HTTP_ROUTE,
    OPERATION,
    RUN_ID,
    WEBSOCKET_COMMAND_SPAN,
)
from my_agent.observability.semantics import (
    API_VERSION as API_VERSION_ATTRIBUTE,
)
from my_agent.projects.models import ProjectAttachment, ProjectProjection
from my_agent.projects.service import ProjectConflictError, ProjectService
from my_agent.sources.models import SourceView
from my_agent.sources.service import SourceService
from my_agent.storage.projection_protocol import ConversationSearchHit, ProjectionStore
from my_agent.storage.protocol import ConcurrencyError

API_VERSION = "1"
API_VERSION_HEADER = "X-My-Agent-API-Version"


class RunBudgetInput(BaseModel):
    """允许请求只覆盖单个维度, 完整约束在与 Settings 合并后验证。"""

    max_turns: int = Field(default=200, ge=1, le=200)
    max_total_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens_per_call: int | None = Field(default=None, ge=1)
    max_wall_time_seconds: float | None = Field(default=18000, gt=0)
    max_cost_usd: Decimal | None = Field(default=None, gt=0)
    pricing: ModelPricing | None = None
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    task_difficulty: Literal["simple", "standard", "complex"] | None = None
    require_prompt_caching: bool = False
    max_repeated_tool_calls: int = Field(default=3, ge=2, le=20)


class StartRunRequest(BaseModel):
    """创建 run 的公开请求体; model 和 instructions 可按请求覆盖默认值."""

    input: str
    model: str | None = None
    instructions: str | None = None
    budget: RunBudgetInput | None = None


class ResumeRunRequest(BaseModel):
    """人工审批请求体."""

    decision: ApprovalDecision
    action_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    scope: ApprovalScope = ApprovalScope.ONCE


class FollowUpRequest(BaseModel):
    """向会话追加一条消息; 模型和指令只影响新 Run."""

    input: str
    model: str | None = None
    instructions: str | None = None
    budget: RunBudgetInput | None = None


class SteerRunRequest(BaseModel):
    """向活动 Run 排队一条下一安全点纠偏。"""

    input: str


class RuntimeCapabilitiesView(BaseModel):
    """当前组合根可实际提供的模型能力, 以及这次进程绑定的工作区。"""

    provider: str
    default_model: str
    capabilities: ModelProviderCapabilities
    workspace: str


class ToolContractView(BaseModel):
    """发给模型的公开工具契约, 不含权限或执行细节。"""

    name: str
    description: str
    input_schema: dict[str, Any]


class WebSocketCommand(BaseModel):
    """客户端双向控制命令; 正文只传给 Runtime, 不进入错误或 Trace。"""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=128)
    action: Literal[
        "start",
        "follow_up",
        "steer",
        "cancel",
        "retry",
        "undo",
        "resume",
        "recover",
    ]
    input: str | None = None
    run_id: UUID | None = None
    conversation_id: UUID | None = None
    model: str | None = None
    instructions: str | None = None
    decision: ApprovalDecision | None = None
    action_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    approval_scope: ApprovalScope = ApprovalScope.ONCE
    budget: RunBudgetInput | None = None


class ApiErrorDetail(BaseModel):
    """所有 HTTP 与 WebSocket 边界共用的安全错误结构。"""

    code: str
    message: str
    retryable: bool = False
    correlation_id: str


class ApiErrorEnvelope(BaseModel):
    error: ApiErrorDetail
    # 1.9 前 FastAPI 的错误只暴露 detail; v1 内保留只读别名避免旧客户端骤然失效.
    detail: str


class ProtocolView(BaseModel):
    api_version: str
    event_schema_version: int
    minimum_readable_event_schema_version: int
    transports: list[str]
    compatibility_policy: str


class CreateProjectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    instructions: str = Field(default="", max_length=20_000)


class UpdateProjectRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    instructions: str | None = Field(default=None, max_length=20_000)


def create_app(settings: Settings | None = None) -> FastAPI:
    """创建可测试的 FastAPI 实例, 测试可注入独立 Settings."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
        # 依赖随应用生命周期创建和释放, 避免数据库连接泄漏.
        container = await build_container(settings)
        application.state.container = container
        default_records = container.settings.workspace / "workspace"
        application.state.gaia_archive = GaiaRecordArchive(
            container.settings.gaia_record_roots
            or [
                default_records if default_records.is_dir() else container.settings.workspace,
            ]
        )
        try:
            yield
        finally:
            await container.close()

    application = FastAPI(
        title="My Agent Runtime",
        version="0.3.0",
        description="Transparent event-driven Agent Runtime API.",
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def protocol_boundary(request: Request, call_next: RequestResponseEndpoint) -> Response:
        correlation_id = str(uuid4())
        request.state.correlation_id = correlation_id
        requested_version = request.headers.get(API_VERSION_HEADER)
        container = _container(request)
        with (
            _incoming_trace_context(request.headers),
            container.observability.start_span(
                API_REQUEST_SPAN,
                {
                    OPERATION: "api.request",
                    API_VERSION_ATTRIBUTE: requested_version or API_VERSION,
                    API_AUTH_CONFIGURED: container.settings.api_bearer_token is not None,
                    HTTP_REQUEST_METHOD: request.method,
                },
            ) as span,
        ):
            if request.url.path.startswith("/v1/") and requested_version not in {
                None,
                API_VERSION,
            }:
                response = _error_response(
                    426,
                    "unsupported_api_version",
                    f"Use API version {API_VERSION}.",
                    correlation_id,
                )
            elif request.url.path.startswith("/v1/") and not _http_authenticated(request):
                response = _error_response(
                    401,
                    "authentication_required",
                    "A valid Bearer token is required.",
                    correlation_id,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            else:
                response = await call_next(request)
            response.headers[API_VERSION_HEADER] = API_VERSION
            response.headers["X-Correlation-ID"] = correlation_id
            if request.url.path.startswith(("/v1/api-exchanges", "/v1/gaia/")):
                response.headers["Cache-Control"] = "no-store"
                response.headers["X-Content-Type-Options"] = "nosniff"
            route = request.scope.get("route")
            route_path = getattr(route, "path", None)
            if isinstance(route_path, str):
                span.set_attribute(HTTP_ROUTE, route_path)
            span.set_attribute(HTTP_RESPONSE_STATUS_CODE, response.status_code)
            if response.status_code >= 400:
                span.set_error(_status_error_code(response.status_code))
            return response

    @application.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        return _error_response(
            error.status_code,
            _status_error_code(error.status_code),
            str(error.detail),
            _correlation_id(request),
            retryable=error.status_code in {409, 429, 503},
            headers=error.headers,
        )

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        del error
        return _error_response(
            422,
            "invalid_request",
            "Request shape or field value is invalid.",
            _correlation_id(request),
        )

    @application.exception_handler(InstructionLoadError)
    async def instruction_error(request: Request, error: InstructionLoadError) -> JSONResponse:
        return _error_response(422, "instruction_load_error", str(error), _correlation_id(request))

    @application.exception_handler(Exception)
    async def internal_error(request: Request, error: Exception) -> JSONResponse:
        del error
        return _error_response(
            500,
            "internal_error",
            "The operation failed; inspect the correlated runtime events.",
            _correlation_id(request),
        )

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/v1/protocol", response_model=ProtocolView)
    async def protocol() -> ProtocolView:
        return ProtocolView(
            api_version=API_VERSION,
            event_schema_version=CURRENT_EVENT_SCHEMA_VERSION,
            minimum_readable_event_schema_version=MINIMUM_READABLE_EVENT_SCHEMA_VERSION,
            transports=["http", "sse", "websocket"],
            compatibility_policy=(
                "Additive changes remain within v1; incompatible HTTP or command changes require "
                "a new URL version, while persisted events retain conservative readers and "
                "migrations."
            ),
        )

    @application.get("/v1/capabilities", response_model=RuntimeCapabilitiesView)
    async def capabilities(
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> RuntimeCapabilitiesView:
        return RuntimeCapabilitiesView(
            provider="router" if container.settings.model_routes else container.settings.provider,
            default_model=container.settings.resolved_model,
            capabilities=container.runtime.model_capabilities,
            workspace=str(container.settings.workspace),
        )

    @application.get("/v1/tools", response_model=list[ToolContractView])
    async def list_tools(
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> list[ToolContractView]:
        return [
            ToolContractView(
                name=spec.name,
                description=spec.description,
                input_schema=spec.input_schema,
            )
            for spec in container.runtime.tool_specs
        ]

    @application.get("/v1/projects", response_model=list[ProjectProjection])
    async def list_projects(
        projects: Annotated[ProjectService, Depends(_project_service)],
    ) -> list[ProjectProjection]:
        return [_active_project_view(project) for project in await projects.list()]

    @application.post("/v1/projects", response_model=ProjectProjection, status_code=201)
    async def create_project(
        body: CreateProjectRequest,
        projects: Annotated[ProjectService, Depends(_project_service)],
    ) -> ProjectProjection:
        try:
            return _active_project_view(
                await projects.create(body.name, instructions=body.instructions)
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @application.get("/v1/projects/{project_id}", response_model=ProjectProjection)
    async def get_project(
        project_id: UUID,
        projects: Annotated[ProjectService, Depends(_project_service)],
    ) -> ProjectProjection:
        try:
            return _active_project_view(await projects.get(project_id))
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.patch("/v1/projects/{project_id}", response_model=ProjectProjection)
    async def update_project(
        project_id: UUID,
        body: UpdateProjectRequest,
        projects: Annotated[ProjectService, Depends(_project_service)],
    ) -> ProjectProjection:
        try:
            return _active_project_view(
                await projects.update(
                    project_id,
                    name=body.name,
                    instructions=body.instructions,
                )
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ProjectConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @application.post(
        "/v1/projects/{project_id}/attachments",
        response_model=ProjectAttachment,
        status_code=201,
    )
    async def upload_project_attachment(
        project_id: UUID,
        file: Annotated[UploadFile, File()],
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> ProjectAttachment:
        projects = _required_project_service(container)
        content = await file.read(container.settings.project_attachment_max_bytes + 1)
        try:
            return await projects.upload(
                project_id,
                filename=file.filename or "attachment.bin",
                media_type=file.content_type or "application/octet-stream",
                content=content,
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ProjectConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @application.delete(
        "/v1/projects/{project_id}/attachments/{attachment_id}",
        response_model=ProjectProjection,
    )
    async def remove_project_attachment(
        project_id: UUID,
        attachment_id: UUID,
        projects: Annotated[ProjectService, Depends(_project_service)],
    ) -> ProjectProjection:
        try:
            return _active_project_view(await projects.remove_attachment(project_id, attachment_id))
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.get("/v1/projects/{project_id}/attachments/{attachment_id}/content")
    async def download_project_attachment(
        project_id: UUID,
        attachment_id: UUID,
        projects: Annotated[ProjectService, Depends(_project_service)],
    ) -> Response:
        try:
            attachment, content = await projects.attachment_content(project_id, attachment_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        return Response(
            content,
            media_type=attachment.media_type,
            headers={
                "Content-Disposition": (
                    f"attachment; filename*=UTF-8''{quote(attachment.filename)}"
                ),
                "X-Content-SHA256": attachment.sha256,
            },
        )

    @application.post("/v1/projects/{project_id}/runs", response_model=RunView)
    async def start_project_run(
        project_id: UUID,
        body: StartRunRequest,
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> RunView:
        projects = _required_project_service(container)
        try:
            project, instructions = await projects.runtime_instructions(
                project_id,
                body.instructions or container.settings.instructions,
            )
            view = await container.service.start(
                body.input,
                model=body.model or container.settings.resolved_model,
                instructions=instructions,
                budget=_resolve_budget(body.budget, container.settings),
                workspace=container.settings.workspace / project.workspace_path,
            )
            assert view.state.conversation_id is not None
            await projects.link_conversation(project_id, view.state.conversation_id)
            return view
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.post("/v1/projects/{project_id}/runs/sse")
    async def stream_project_run_sse(
        project_id: UUID,
        body: StartRunRequest,
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> StreamingResponse:
        projects = _required_project_service(container)
        try:
            project, instructions = await projects.runtime_instructions(
                project_id,
                body.instructions or container.settings.instructions,
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

        events = container.runtime.start(
            body.input,
            model=body.model or container.settings.resolved_model,
            instructions=instructions,
            budget=_resolve_budget(body.budget, container.settings),
            workspace=container.settings.workspace / project.workspace_path,
        )
        try:
            first_event = await anext(events)
        except StopAsyncIteration as error:
            raise HTTPException(status_code=500, detail="Runtime emitted no events.") from error
        await projects.link_conversation(project_id, first_event.resolved_conversation_id)

        async def generate() -> AsyncIterator[str]:
            yield _format_sse(first_event)
            async for event in events:
                yield _format_sse(event)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @application.post("/v1/runs", response_model=RunView)
    async def start_run(
        body: StartRunRequest,
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> RunView:
        # 普通接口等待当前 run 到达完成、失败或暂停后返回完整 RunView.
        return await container.service.start(
            body.input,
            model=body.model or container.settings.resolved_model,
            instructions=body.instructions or container.settings.instructions,
            budget=_resolve_budget(body.budget, container.settings),
        )

    @application.post("/v1/runs/stream")
    async def stream_run(
        body: StartRunRequest,
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> StreamingResponse:
        events = container.runtime.start(
            body.input,
            model=body.model or container.settings.resolved_model,
            instructions=body.instructions or container.settings.instructions,
            budget=_resolve_budget(body.budget, container.settings),
        )
        try:
            first_event = await anext(events)
        except StopAsyncIteration as error:
            raise HTTPException(status_code=500, detail="Runtime emitted no events.") from error

        async def generate() -> AsyncIterator[str]:
            # 一行一个 JSON 事件, 浏览器或桌面前端可以边执行边渲染时间线.
            yield first_event.model_dump_json() + "\n"
            async for event in events:
                yield event.model_dump_json() + "\n"

        return StreamingResponse(generate(), media_type="application/x-ndjson")

    @application.post("/v1/runs/sse")
    async def stream_run_sse(
        body: StartRunRequest,
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> StreamingResponse:
        events = container.runtime.start(
            body.input,
            model=body.model or container.settings.resolved_model,
            instructions=body.instructions or container.settings.instructions,
            budget=_resolve_budget(body.budget, container.settings),
        )
        try:
            first_event = await anext(events)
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
            return await service.resume(
                run_id,
                body.decision,
                action_digest=body.action_digest,
                scope=body.scope,
            )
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

    async def archive_read[T](operation: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        try:
            return await asyncio.to_thread(operation, *args, **kwargs)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="GAIA evidence was not found.") from error
        except PermissionError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        except (OSError, ValueError, sqlite3.Error) as error:
            raise HTTPException(
                status_code=409, detail=f"Saved evidence is unreadable ({type(error).__name__})."
            ) from error

    def gaia_archive() -> GaiaRecordArchive:
        return application.state.gaia_archive

    @application.get("/v1/gaia/attempts")
    async def list_gaia_attempts(
        query: Annotated[str, Query(max_length=500)] = "",
        level: Annotated[int | None, Query(ge=1, le=3)] = None,
        batch: str = "",
        status: str = "",
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> dict[str, Any]:
        return await archive_read(
            gaia_archive().list,
            query=query,
            level=level,
            batch=batch,
            status=status,
            offset=offset,
            limit=limit,
        )

    @application.get("/v1/gaia/attempts/{attempt_id}")
    async def get_gaia_attempt(attempt_id: str, include_restricted: bool = False) -> dict[str, Any]:
        return await archive_read(
            gaia_archive().detail, attempt_id, include_restricted=include_restricted
        )

    @application.get("/v1/gaia/attempts/{attempt_id}/events/{event_id}")
    async def get_gaia_event(
        attempt_id: str, event_id: UUID, include_restricted: bool = False
    ) -> dict[str, Any]:
        events = await archive_read(
            gaia_archive().events,
            attempt_id,
            preview=False,
            event_id=event_id,
            include_restricted=include_restricted,
        )
        if not events:
            raise HTTPException(
                status_code=404, detail="Event is unavailable in this attempt or sensitivity scope."
            )
        return events[0]

    @application.get("/v1/gaia/attempts/{attempt_id}/events")
    async def download_gaia_events(
        attempt_id: str, include_restricted: bool = False
    ) -> StreamingResponse:
        await archive_read(gaia_archive().get, attempt_id)
        return StreamingResponse(
            gaia_archive().event_download(attempt_id, include_restricted=include_restricted),
            media_type="application/x-ndjson",
            headers={"Content-Disposition": f'attachment; filename="gaia-{attempt_id}.ndjson"'},
        )

    async def gaia_artifact_service(
        attempt_id: str,
    ) -> tuple[ArtifactService, UUID, list[AgentEvent]]:
        archive = gaia_archive()
        record = await archive_read(archive.get, attempt_id)
        snapshot = await archive_read(archive.snapshot, attempt_id)
        blobs = LocalArtifactStore(archive.blob_root(attempt_id))
        return ArtifactService(snapshot, blobs), UUID(record["conversation_id"]), snapshot.events

    @application.get("/v1/gaia/attempts/{attempt_id}/sources", response_model=list[SourceView])
    async def get_gaia_sources(
        attempt_id: str, include_restricted: bool = False
    ) -> list[SourceView]:
        archive = gaia_archive()
        record = await archive_read(archive.get, attempt_id)
        snapshot = await archive_read(archive.snapshot, attempt_id)
        if not snapshot.events:
            return []
        return await SourceService(snapshot).list(
            UUID(record["conversation_id"]), include_restricted=include_restricted
        )

    @application.get(
        "/v1/gaia/attempts/{attempt_id}/artifacts", response_model=list[ArtifactMetadata]
    )
    async def get_gaia_artifacts(
        attempt_id: str, include_restricted: bool = False
    ) -> list[ArtifactMetadata]:
        service, conversation_id, events = await gaia_artifact_service(attempt_id)
        identifiers = {
            event.artifact_id
            for event in events
            if event.artifact_id
            and event.type.value == "artifact.created"
            and (include_restricted or event.sensitivity != SensitivityLevel.RESTRICTED)
        }
        return [
            await service.metadata(
                identifier, conversation_id=conversation_id, include_restricted=include_restricted
            )
            for identifier in sorted(identifiers)
        ]

    @application.get(
        "/v1/gaia/attempts/{attempt_id}/artifacts/{artifact_id}/preview",
        response_model=ArtifactPreview,
    )
    async def preview_gaia_artifact(
        attempt_id: str, artifact_id: str, include_restricted: bool = False
    ) -> ArtifactPreview:
        service, conversation_id, _ = await gaia_artifact_service(attempt_id)
        try:
            return await service.preview(
                artifact_id, conversation_id=conversation_id, include_restricted=include_restricted
            )
        except ArtifactAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        except (OSError, ValueError) as error:
            raise HTTPException(
                status_code=409, detail="Saved artifact is missing or unreadable."
            ) from error

    @application.get("/v1/gaia/attempts/{attempt_id}/artifacts/{artifact_id}/content")
    async def download_gaia_artifact(
        attempt_id: str, artifact_id: str, include_restricted: bool = False
    ) -> Response:
        service, conversation_id, _ = await gaia_artifact_service(attempt_id)
        try:
            metadata, content = await service.export(
                artifact_id, conversation_id=conversation_id, include_restricted=include_restricted
            )
        except ArtifactAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        except (OSError, ValueError) as error:
            raise HTTPException(
                status_code=409, detail="Saved artifact is missing or unreadable."
            ) from error
        return Response(
            content,
            media_type=metadata.media_type,
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(metadata.filename)}",
                "X-Content-SHA256": metadata.sha256,
            },
        )

    @application.get("/v1/conversations/recent", response_model=list[ConversationSummary])
    async def list_recent_conversations(
        service: Annotated[AgentService, Depends(_service)],
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> list[ConversationSummary]:
        return (await service.list_conversations())[:limit]

    @application.get("/v1/conversations/{conversation_id}", response_model=ConversationView)
    async def get_conversation(
        conversation_id: UUID,
        service: Annotated[AgentService, Depends(_service)],
    ) -> ConversationView:
        try:
            return await service.get_conversation(conversation_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.get("/v1/conversations", response_model=list[ConversationSearchHit])
    async def search_conversations(
        projection_store: Annotated[ProjectionStore, Depends(_projection_store)],
        query: Annotated[str, Query(min_length=1, max_length=500)],
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        include_restricted: bool = False,
    ) -> list[ConversationSearchHit]:
        return await projection_store.search_conversations(
            query,
            limit=limit,
            include_restricted=include_restricted,
        )

    @application.get(
        "/v1/conversations/{conversation_id}/sources",
        response_model=list[SourceView],
    )
    async def list_conversation_sources(
        conversation_id: UUID,
        source_service: Annotated[SourceService, Depends(_source_service)],
        include_restricted: bool = False,
    ) -> list[SourceView]:
        try:
            return await source_service.list(conversation_id, include_restricted=include_restricted)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.get("/v1/conversations/{conversation_id}/timeline")
    async def conversation_timeline(
        conversation_id: UUID,
        container: Annotated[ApplicationComponents, Depends(_container)],
        include_restricted: bool = False,
    ) -> list[AgentEvent]:
        events = await container.event_store.load_conversation(conversation_id)
        if not events:
            raise HTTPException(status_code=404, detail="Conversation was not found.")
        if include_restricted:
            return events
        return [event for event in events if event.sensitivity != SensitivityLevel.RESTRICTED]

    @application.get("/v1/observability", response_model=ObservabilitySnapshot)
    async def observability_snapshot(
        container: Annotated[ApplicationComponents, Depends(_container)],
        conversation_id: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=1_000)] = 200,
    ) -> ObservabilitySnapshot:
        return container.recent_spans.snapshot(
            conversation_id=str(conversation_id) if conversation_id is not None else None,
            limit=limit,
        )

    @application.get("/v1/api-exchanges")
    async def api_exchanges(
        container: Annotated[ApplicationComponents, Depends(_container)],
        conversation_id: UUID | None = None,
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> dict[str, Any]:
        if container.api_capture is None:
            raise HTTPException(status_code=503, detail="API capture store is unavailable.")
        return await asyncio.to_thread(
            container.api_capture.list,
            conversation_id=str(conversation_id) if conversation_id is not None else None,
            after=after,
            limit=limit,
        )

    @application.get("/v1/api-exchanges/{exchange_id}/body")
    async def api_exchange_body(
        exchange_id: UUID,
        direction: Literal["request", "response"],
        container: Annotated[ApplicationComponents, Depends(_container)],
        offset_bytes: Annotated[int, Query(ge=0)] = 0,
        limit_bytes: Annotated[int, Query(ge=1, le=1_048_576)] = 65_536,
    ) -> dict[str, Any]:
        if container.api_capture is None:
            raise HTTPException(status_code=503, detail="API capture store is unavailable.")
        try:
            return await asyncio.to_thread(
                container.api_capture.read,
                str(exchange_id),
                direction,
                offset=offset_bytes,
                limit=limit_bytes,
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail="API exchange was not found.") from error

    @application.get("/v1/api-exchanges/{exchange_id}/content")
    async def api_exchange_content(
        exchange_id: UUID,
        direction: Literal["request", "response"],
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> StreamingResponse:
        if container.api_capture is None:
            raise HTTPException(status_code=503, detail="API capture store is unavailable.")
        try:
            first = await asyncio.to_thread(container.api_capture.read, str(exchange_id), direction)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="API exchange was not found.") from error
        store = container.api_capture

        async def content() -> AsyncIterator[bytes]:
            page = first
            total = int(first["total_bytes"])
            offset = 0
            while offset < total:
                raw = base64.b64decode(page["content_base64"])
                if not raw:
                    break
                yield raw[: total - offset]
                offset += len(raw)
                if offset < total:
                    page = await asyncio.to_thread(
                        store.read,
                        str(exchange_id),
                        direction,
                        offset=offset,
                    )

        return StreamingResponse(
            content(),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{exchange_id}-{direction}.txt"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    @application.get(
        "/v1/conversations/{conversation_id}/artifacts",
        response_model=list[ArtifactMetadata],
    )
    async def list_artifacts(
        conversation_id: UUID,
        projection_store: Annotated[ProjectionStore, Depends(_projection_store)],
        include_restricted: bool = False,
    ) -> list[ArtifactMetadata]:
        return await projection_store.list_artifacts(
            conversation_id,
            include_restricted=include_restricted,
        )

    @application.get(
        "/v1/conversations/{conversation_id}/artifacts/{artifact_id}/preview",
        response_model=ArtifactPreview,
    )
    async def preview_artifact(
        conversation_id: UUID,
        artifact_id: str,
        artifact_service: Annotated[ArtifactService, Depends(_artifact_service)],
        include_restricted: bool = False,
        limit_bytes: Annotated[int, Query(ge=1, le=65_536)] = 65_536,
    ) -> ArtifactPreview:
        try:
            return await artifact_service.preview(
                artifact_id,
                conversation_id=conversation_id,
                include_restricted=include_restricted,
                limit_bytes=limit_bytes,
            )
        except ArtifactAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error

    @application.get("/v1/conversations/{conversation_id}/artifacts/{artifact_id}/content")
    async def download_artifact(
        conversation_id: UUID,
        artifact_id: str,
        artifact_service: Annotated[ArtifactService, Depends(_artifact_service)],
        include_restricted: bool = False,
    ) -> Response:
        try:
            metadata, content = await artifact_service.export(
                artifact_id,
                conversation_id=conversation_id,
                include_restricted=include_restricted,
            )
        except ArtifactAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        return Response(
            content,
            media_type=metadata.media_type,
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(metadata.filename)}",
                "X-Content-SHA256": metadata.sha256,
            },
        )

    @application.post("/v1/conversations/{conversation_id}/undo", response_model=ConversationView)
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

    @application.post(
        "/v1/conversations/{conversation_id}/authorizations/{grant_event_id}/revoke",
        response_model=ConversationView,
    )
    async def revoke_conversation_authorization(
        conversation_id: UUID,
        grant_event_id: UUID,
        service: Annotated[AgentService, Depends(_service)],
    ) -> ConversationView:
        try:
            return await service.revoke_authorization(conversation_id, grant_event_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (ConcurrencyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.post("/v1/conversations/{conversation_id}/messages", response_model=RunView)
    async def follow_up(
        conversation_id: UUID,
        body: FollowUpRequest,
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> RunView:
        try:
            instructions = await _follow_up_instructions(
                container,
                conversation_id,
                body.instructions or container.settings.instructions,
            )
            return await container.service.follow_up(
                conversation_id,
                body.input,
                model=body.model or container.settings.resolved_model,
                instructions=instructions,
                budget=_resolve_budget(body.budget, container.settings),
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (ConcurrencyError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.post("/v1/conversations/{conversation_id}/messages/sse")
    async def follow_up_sse(
        conversation_id: UUID,
        body: FollowUpRequest,
        container: Annotated[ApplicationComponents, Depends(_container)],
    ) -> StreamingResponse:
        instructions = await _follow_up_instructions(
            container,
            conversation_id,
            body.instructions or container.settings.instructions,
        )
        events = container.runtime.follow_up(
            conversation_id,
            body.input,
            model=body.model or container.settings.resolved_model,
            instructions=instructions,
            budget=_resolve_budget(body.budget, container.settings),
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

    @application.websocket("/v1/ws")
    async def runtime_websocket(websocket: WebSocket) -> None:
        """在一条连接上流式输出事件, 并并发接收 Steering/Cancel 控制。

        外层循环始终负责接收命令; 耗时的 start/follow_up/retry 等操作放入 ``active_task``,
        因而连接仍能收到控制命令。为避免同一连接内多个主运行争抢顺序, 任一时刻只允许一个
        active_task, 但 steer/cancel 可以并行进入其 Run 的 append-only 事件流。
        """

        if not _websocket_authenticated(websocket):
            await websocket.close(code=4401, reason="Authentication required.")
            return
        await websocket.accept()
        container: ApplicationComponents = websocket.app.state.container
        trace_token = attach(TraceContextTextMapPropagator().extract(websocket.headers))
        send_lock = asyncio.Lock()
        active_task: asyncio.Task[None] | None = None
        seen_request_ids: set[str] = set()

        async def send(payload: dict[str, object]) -> None:
            # 主操作任务和控制命令都可能发送帧; 锁保证单个 JSON frame 不会并发交错。
            async with send_lock:
                await websocket.send_json(payload)

        try:
            while True:
                raw = await websocket.receive_json()
                try:
                    command = WebSocketCommand.model_validate(raw)
                except ValueError:
                    await send(
                        _ws_error(
                            _request_id_from_raw(raw),
                            "invalid_command",
                            "Command shape or field type is invalid.",
                        )
                    )
                    continue

                if command.request_id in seen_request_ids:
                    # request_id 只在当前连接内去重, 帮助客户端把事件和操作终态配对。
                    await send(
                        _ws_error(
                            command.request_id,
                            "duplicate_request_id",
                            "request_id must be unique within one connection.",
                        )
                    )
                    continue
                seen_request_ids.add(command.request_id)

                if command.action in {"steer", "cancel"}:
                    # 控制操作必须由接收循环立即处理, 不能排到 active_task 结束之后。
                    await _handle_ws_control(command, container, send)
                    continue
                if active_task is not None and not active_task.done():
                    await send(
                        _ws_error(
                            command.request_id,
                            "operation_in_progress",
                            "Wait for the active streaming operation to finish.",
                            retryable=True,
                        )
                    )
                    continue
                active_task = asyncio.create_task(_stream_ws_operation(command, container, send))
                # 不 await 主操作, 接收循环才能继续工作; 回调负责取走后台异常, 避免事件循环
                # 报出“Task exception was never retrieved”。
                active_task.add_done_callback(_consume_ws_task_result)
        except WebSocketDisconnect:
            if active_task is not None and not active_task.done():
                active_task.cancel()
                with suppress(asyncio.CancelledError):
                    await active_task
        finally:
            detach(trace_token)

    web_root = Path(__file__).with_name("web_dist")
    if web_root.is_dir():
        # API 路由先注册; 根 mount 仅交付由 1.9b 构建并随 wheel 打包的静态工作台.
        application.mount("/", StaticFiles(directory=web_root, html=True), name="web")

    return application


def _container(request: Request) -> ApplicationComponents:
    """从应用生命周期状态中取得共享组合根."""

    return request.app.state.container


@contextmanager
def _incoming_trace_context(headers: Mapping[str, str]) -> Generator[None, None, None]:
    token = attach(TraceContextTextMapPropagator().extract(headers))
    try:
        yield
    finally:
        detach(token)


def _service(request: Request) -> AgentService:
    """FastAPI dependency, 隐藏容器中的其他基础设施对象."""

    return _container(request).service


def _projection_store(request: Request) -> ProjectionStore:
    store = _container(request).projection_store
    if store is None:
        raise HTTPException(status_code=503, detail="Query projection is unavailable.")
    return store


def _artifact_service(request: Request) -> ArtifactService:
    service = _container(request).artifact_service
    if service is None:
        raise HTTPException(status_code=503, detail="Artifact service is unavailable.")
    return service


def _project_service(request: Request) -> ProjectService:
    return _required_project_service(_container(request))


def _source_service(request: Request) -> SourceService:
    service = _container(request).source_service
    if service is None:
        raise HTTPException(status_code=503, detail="Source service is unavailable.")
    return service


def _required_project_service(container: ApplicationComponents) -> ProjectService:
    service = container.project_service
    if service is None:
        raise HTTPException(status_code=503, detail="Project service is unavailable.")
    return service


def _active_project_view(project: ProjectProjection) -> ProjectProjection:
    return project.model_copy(update={"attachments": project.active_attachments})


async def _follow_up_instructions(
    container: ApplicationComponents,
    conversation_id: UUID,
    base_instructions: str,
) -> str:
    projects = _required_project_service(container)
    project = await projects.project_for_conversation(conversation_id)
    if project is None:
        return base_instructions
    _, instructions = await projects.runtime_instructions(project.project_id, base_instructions)
    return instructions


def _http_authenticated(request: Request) -> bool:
    configured = _container(request).settings.api_bearer_token
    if configured is None:
        return True
    scheme, separator, credential = request.headers.get("Authorization", "").partition(" ")
    return bool(
        separator
        and scheme.lower() == "bearer"
        and hmac.compare_digest(credential, configured.get_secret_value())
    )


def _websocket_authenticated(websocket: WebSocket) -> bool:
    container = cast(ApplicationComponents, websocket.app.state.container)
    configured = container.settings.api_bearer_token
    if configured is None:
        return True
    scheme, separator, credential = websocket.headers.get("Authorization", "").partition(" ")
    return bool(
        separator
        and scheme.lower() == "bearer"
        and hmac.compare_digest(credential, configured.get_secret_value())
    )


def _correlation_id(request: Request) -> str:
    value = getattr(request.state, "correlation_id", None)
    return value if isinstance(value, str) else str(uuid4())


def _status_error_code(status_code: int) -> str:
    return {
        400: "invalid_request",
        401: "authentication_required",
        403: "access_denied",
        404: "not_found",
        409: "operation_conflict",
        422: "invalid_request",
        426: "unsupported_api_version",
        429: "rate_limited",
        503: "service_unavailable",
    }.get(status_code, "internal_error" if status_code >= 500 else "request_rejected")


def _error_response(
    status_code: int,
    code: str,
    message: str,
    correlation_id: str,
    *,
    retryable: bool = False,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    response_headers = dict(headers or {})
    response_headers[API_VERSION_HEADER] = API_VERSION
    response_headers["X-Correlation-ID"] = correlation_id
    detail = ApiErrorDetail(
        code=code,
        message=message,
        retryable=retryable,
        correlation_id=correlation_id,
    )
    envelope = ApiErrorEnvelope(
        error=detail,
        detail=message,
    )
    return JSONResponse(
        envelope.model_dump(mode="json"),
        status_code=status_code,
        headers=response_headers,
    )


def _ws_error(
    request_id: str,
    code: str,
    message: str,
    *,
    retryable: bool = False,
) -> dict[str, object]:
    detail = ApiErrorDetail(
        code=code,
        message=message,
        retryable=retryable,
        correlation_id=str(uuid4()),
    )
    return {
        "type": "error",
        "request_id": request_id,
        "error": detail.model_dump(mode="json"),
        # 兼容 1.9 前的 WebSocket error frame; 新客户端只读取 error.
        "code": code,
        "message": message,
    }


def _format_sse(event: AgentEvent) -> str:
    """把稳定 AgentEvent 编码成标准 SSE frame。"""

    return f"id: {event.id}\nevent: {event.type.value}\ndata: {event.model_dump_json()}\n\n"


def _request_id_from_raw(raw: object) -> str:
    """尽力关联无效命令, 但不回显其他原始字段。"""

    if isinstance(raw, dict):
        request_id = cast(dict[str, object], raw).get("request_id")
        if isinstance(request_id, str):
            return request_id
    return "unknown"


def _consume_ws_task_result(task: asyncio.Task[None]) -> None:
    """读取后台发送任务结果, 避免断连竞态产生未检索异常。"""

    with suppress(asyncio.CancelledError, Exception):
        task.result()


def _required(value: object | None, field: str) -> object:
    if value is None:
        raise ValueError(f"Command requires {field}.")
    return value


def _resolve_budget(budget: RunBudgetInput | None, settings: Settings) -> RunBudget | None:
    """把请求中显式预算字段覆盖到组合根默认值, 防止缺省字段放宽限制。

    请求只传一个字段时, 其余字段仍继承服务端限制, 而不是由 Pydantic 请求模型的空值覆盖。
    返回的 RunBudget 稍后会完整写入 run.started, 使进程重启后继续遵守同一预算。
    """

    if budget is None:
        return None
    pricing = None
    if settings.pricing_version is not None:
        pricing = {
            "version": settings.pricing_version,
            "input_usd_per_million_tokens": settings.input_usd_per_million_tokens,
            "output_usd_per_million_tokens": settings.output_usd_per_million_tokens,
        }
    values: dict[str, object] = {
        "max_turns": settings.max_turns,
        "max_total_tokens": settings.max_total_tokens,
        "max_output_tokens_per_call": settings.max_output_tokens_per_call,
        "max_wall_time_seconds": settings.max_wall_time_seconds,
        "terminal_synthesis_enabled": settings.terminal_synthesis_enabled,
        "max_cost_usd": settings.max_cost_usd,
        "pricing": pricing,
        "reasoning_effort": settings.reasoning_effort,
        "task_difficulty": settings.task_difficulty,
        "require_prompt_caching": settings.require_prompt_caching,
        "max_repeated_tool_calls": settings.max_repeated_tool_calls,
    }
    for field in budget.model_fields_set:
        values[field] = getattr(budget, field)
    return RunBudget.model_validate(values)


async def _command_events(
    command: WebSocketCommand,
    container: ApplicationComponents,
) -> AsyncIterator[AgentEvent]:
    """把 WebSocket 命令映射到既有 Runtime 事件流, 不产生旁路状态。

    该函数只选择对应公开入口并补齐默认配置。下面统一 ``async for`` 的结果就是 Runtime
    已持久化的 AgentEvent, WebSocket 不自行合成业务事件。
    """

    if command.action == "start":
        user_input = str(_required(command.input, "input"))
        events = container.runtime.start(
            user_input,
            model=command.model or container.settings.resolved_model,
            instructions=command.instructions or container.settings.instructions,
            budget=_resolve_budget(command.budget, container.settings),
        )
    elif command.action == "follow_up":
        conversation_id = _required(command.conversation_id, "conversation_id")
        assert isinstance(conversation_id, UUID)
        user_input = str(_required(command.input, "input"))
        events = container.runtime.follow_up(
            conversation_id,
            user_input,
            model=command.model or container.settings.resolved_model,
            instructions=command.instructions or container.settings.instructions,
            budget=_resolve_budget(command.budget, container.settings),
        )
    elif command.action == "retry":
        run_id = _required(command.run_id, "run_id")
        assert isinstance(run_id, UUID)
        events = container.runtime.retry(run_id)
    elif command.action == "undo":
        conversation_id = _required(command.conversation_id, "conversation_id")
        assert isinstance(conversation_id, UUID)
        events = container.runtime.undo(conversation_id)
    elif command.action == "resume":
        run_id = _required(command.run_id, "run_id")
        decision = _required(command.decision, "decision")
        assert isinstance(run_id, UUID)
        assert isinstance(decision, ApprovalDecision)
        events = container.runtime.resume(
            run_id,
            decision,
            action_digest=command.action_digest,
            scope=command.approval_scope,
        )
    elif command.action == "recover":
        run_id = _required(command.run_id, "run_id")
        assert isinstance(run_id, UUID)
        events = container.runtime.recover(run_id)
    else:
        raise ValueError(f"Action {command.action} is not a streaming operation.")

    async for event in events:
        yield event


async def _stream_ws_operation(
    command: WebSocketCommand,
    container: ApplicationComponents,
    send: Callable[[dict[str, object]], Awaitable[None]],
) -> None:
    """把一个主操作的事件流发送为稳定 WebSocket 信封。

    每条业务事件使用 ``type=event``, 事件流正常结束后再发送
    ``type=operation.completed``。后者表示“传输操作结束”, 真正的 Run 结果仍以
    ``run.completed / run.failed / run.budget_exhausted`` 等领域事件为准。

    失败帧只返回稳定错误分类和关联 ID, 不包含 Prompt、摘要或 Provider 正文。
    """

    attributes: dict[str, str] = {OPERATION: f"websocket.{command.action}"}
    if command.run_id is not None:
        attributes[RUN_ID] = str(command.run_id)
    if command.conversation_id is not None:
        attributes[CONVERSATION_ID] = str(command.conversation_id)
    with container.observability.start_span(WEBSOCKET_COMMAND_SPAN, attributes) as span:
        try:
            async for event in _command_events(command, container):
                span.set_attribute(RUN_ID, str(event.run_id))
                span.set_attribute(CONVERSATION_ID, str(event.resolved_conversation_id))
                await send(
                    {
                        "type": "event",
                        "request_id": command.request_id,
                        "event": event.model_dump(mode="json"),
                    }
                )
            await send({"type": "operation.completed", "request_id": command.request_id})
        except (KeyError, ConcurrencyError, ValueError) as error:
            span.set_error(type(error).__name__)
            await send(
                _ws_error(
                    command.request_id,
                    "operation_rejected",
                    str(error),
                )
            )
        except Exception as error:
            span.set_error(type(error).__name__)
            await send(
                _ws_error(
                    command.request_id,
                    "internal_error",
                    "The operation failed; inspect its events by run id.",
                )
            )


async def _handle_ws_control(
    command: WebSocketCommand,
    container: ApplicationComponents,
    send: Callable[[dict[str, object]], Awaitable[None]],
) -> None:
    """让 Steering/Cancel 在主流式操作进行时进入同一 append-only 事件流。

    Steering 追加 requested 事件, 等待 Runtime 在安全点应用; Cancel 追加取消终态。控制
    命令完成后同样返回事件帧和 operation.completed, 便于客户端独立关联其 request_id。
    """

    attributes = {OPERATION: f"websocket.{command.action}"}
    if command.run_id is not None:
        attributes[RUN_ID] = str(command.run_id)
    with container.observability.start_span(WEBSOCKET_COMMAND_SPAN, attributes) as span:
        try:
            run_id = _required(command.run_id, "run_id")
            assert isinstance(run_id, UUID)
            if command.action == "steer":
                user_input = str(_required(command.input, "input"))
                event = await container.service.steer(run_id, user_input)
            else:
                view = await container.service.cancel(run_id)
                event = view.events[-1]
            span.set_attribute(CONVERSATION_ID, str(event.resolved_conversation_id))
            await send(
                {
                    "type": "event",
                    "request_id": command.request_id,
                    "event": event.model_dump(mode="json"),
                }
            )
            await send({"type": "operation.completed", "request_id": command.request_id})
        except (KeyError, ConcurrencyError, ValueError) as error:
            span.set_error(type(error).__name__)
            await send(
                _ws_error(
                    command.request_id,
                    "operation_rejected",
                    str(error),
                )
            )
        except Exception as error:
            span.set_error(type(error).__name__)
            await send(
                _ws_error(
                    command.request_id,
                    "internal_error",
                    "The control operation failed; inspect events by run id.",
                )
            )


app = create_app()
