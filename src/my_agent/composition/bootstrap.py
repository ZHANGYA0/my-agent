"""项目唯一组合根.

只有这个模块知道具体使用哪个 Provider、EventStore、Policy 和 Sandbox. 核心模块只依赖
Protocol, 因此替换 adapter 时不需要修改 AgentLoop.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from my_agent.application.service import AgentService
from my_agent.artifacts.service import ArtifactService
from my_agent.composition.settings import Settings
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.compactor import LLMContextCompactor
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.domain.models import ModelPricing
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.protocol import ModelProvider
from my_agent.models.providers.anthropic import AnthropicMessagesProvider
from my_agent.models.providers.compatible import OpenAICompatibleChatProvider
from my_agent.models.providers.deepseek import DeepSeekResponsesProvider
from my_agent.models.providers.demo import DemoProvider
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.models.routing import (
    RouteCandidate,
    RoutedModelProvider,
    RouterOptions,
)
from my_agent.observability.protocol import Observability
from my_agent.observability.recent import RecentSpanStore
from my_agent.observability.sandbox import ObservedSandboxBackend
from my_agent.observability.sdk import TelemetryOptions, build_telemetry
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.sandbox.container import DockerContainerSandbox
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import SandboxBackend
from my_agent.storage.projecting_store import ProjectingEventStore
from my_agent.storage.projection_protocol import ProjectionStore
from my_agent.storage.protocol import EventStore
from my_agent.storage.sqlalchemy_projections import SqlAlchemyProjectionStore
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.adapters.sandbox_browser import SandboxedChromiumBrowser
from my_agent.tools.adapters.stdio_mcp import StdioMcpClient
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.command import RunCommandTool
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.builtin.files import ReadTextFileTool, WriteTextFileTool
from my_agent.tools.builtin.mcp import McpCallTool, McpListToolsTool
from my_agent.tools.builtin.results import ReadToolResultTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import AgentTool
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore
from my_agent.tools.secrets import InMemorySecretResolver


@dataclass(slots=True)
class RuntimeContainer:
    """一次应用进程共享的已装配依赖集合."""

    settings: Settings
    service: AgentService
    runtime: AgentLoop
    event_store: EventStore
    observability: Observability
    recent_spans: RecentSpanStore = field(default_factory=RecentSpanStore)
    projection_store: ProjectionStore | None = None
    artifact_service: ArtifactService | None = None
    telemetry_shutdown: Callable[[], None] | None = None

    async def close(self) -> None:
        await self.event_store.close()
        if self.telemetry_shutdown is not None:
            await asyncio.to_thread(self.telemetry_shutdown)


async def build_container(settings: Settings | None = None) -> RuntimeContainer:
    """根据配置创建完整可运行对象图."""

    resolved = settings or Settings()
    workspace = resolved.workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    telemetry = build_telemetry(
        TelemetryOptions(
            enabled=resolved.telemetry_enabled,
            service_name=resolved.telemetry_service_name,
            service_version=resolved.telemetry_service_version,
            environment=resolved.telemetry_environment,
            sample_ratio=resolved.telemetry_sample_ratio,
            otlp_endpoint=resolved.telemetry_otlp_endpoint,
            otlp_headers=(
                resolved.telemetry_otlp_headers.get_secret_value()
                if resolved.telemetry_otlp_headers is not None
                else None
            ),
            export_interval_seconds=resolved.telemetry_export_interval_seconds,
            audit_console_enabled=resolved.telemetry_audit_console_enabled,
        )
    )

    # 本地默认 SQLite; 将 URL 换成 postgresql+asyncpg 即可复用同一端口.
    source_event_store = SqlAlchemyEventStore(resolved.database_url)
    await source_event_store.initialize()
    gateway_options = ModelGatewayOptions(
        max_attempts=resolved.model_max_attempts,
        timeout_seconds=resolved.model_timeout_seconds,
        requests_per_minute=resolved.model_requests_per_minute,
    )
    if resolved.model_routes:
        candidates: list[RouteCandidate] = []
        supported_providers = {"demo", "openai", "deepseek", "anthropic", "compatible"}
        for route in resolved.model_routes:
            if route.provider not in supported_providers:
                raise ValueError(f"Unsupported route provider: {route.provider}.")
            route_settings = resolved.model_copy(
                update={"provider": route.provider, "model": route.model}
            )
            gateway = ModelGateway(build_provider(route_settings), gateway_options)
            declared = gateway.capabilities
            requested = route.capabilities
            unsupported = [
                name
                for name, enabled in requested.model_dump().items()
                if enabled and not getattr(declared, name)
            ]
            if unsupported:
                raise ValueError(
                    f"Route {route.route_id} declares unsupported adapter capabilities: "
                    + ", ".join(unsupported)
                )
            candidates.append(RouteCandidate(route, gateway))
        provider: ModelProvider = RoutedModelProvider(
            candidates,
            RouterOptions(
                failure_threshold=resolved.route_failure_threshold,
                cooldown_seconds=resolved.route_cooldown_seconds,
            ),
        )
    else:
        provider = ModelGateway(build_provider(resolved), gateway_options)

    # 工具、权限和 Sandbox 在这里组合, AgentLoop 不直接 new 具体实现.
    raw_sandbox: SandboxBackend
    if resolved.sandbox_backend == "container":
        raw_sandbox = DockerContainerSandbox(
            workspace,
            image=resolved.sandbox_container_image,
            docker_executable=resolved.sandbox_container_runtime,
        )
    else:
        raw_sandbox = LocalProcessSandbox(workspace)
    sandbox: SandboxBackend = ObservedSandboxBackend(
        raw_sandbox,
        backend_name=resolved.sandbox_backend,
        observability=telemetry.observability,
    )
    tool_result_store = LocalToolResultStore(
        workspace / ".my-agent" / "artifacts",
        legacy_root=workspace / ".my-agent" / "tool-results",
    )
    secret_resolver = InMemorySecretResolver(resolved.secret_definitions)
    tools: list[AgentTool] = [
        EchoTool(),
        ReadTextFileTool(),
        WriteTextFileTool(),
        RunCommandTool(sandbox),
        ReadToolResultTool(tool_result_store),
        WebFetchTool(
            HttpxWebClient(
                allow_private_networks=resolved.allow_private_network_tools,
                allowed_domains=tuple(resolved.network_allowed_domains),
            ),
            secret_resolver,
        ),
    ]
    browser_executable = _resolve_browser_executable(resolved)
    if browser_executable is not None:
        tools.append(
            BrowserRenderTool(
                SandboxedChromiumBrowser(
                    sandbox,
                    browser_executable,
                    allow_private_networks=resolved.allow_private_network_tools,
                    allowed_domains=tuple(resolved.network_allowed_domains),
                )
            )
        )
    if resolved.mcp_servers:
        mcp_client = StdioMcpClient(sandbox, secret_resolver)
        tools.extend(
            [
                McpListToolsTool(mcp_client, resolved.mcp_servers),
                McpCallTool(mcp_client, resolved.mcp_servers),
            ]
        )
    registry = ToolRegistry(tools)
    executor = DefaultToolExecutor(
        registry,
        result_store=tool_result_store,
        artifact_store=tool_result_store,
    )
    observability = telemetry.observability
    projection_store = SqlAlchemyProjectionStore(source_event_store.engine)
    event_store = ProjectingEventStore(
        source_event_store,
        projection_store,
        observability=observability,
        audit=telemetry.audit,
    )
    # 投影不是事实源; 每次启动从事实事件校准, 兼容升级和上次投影失败.
    await event_store.rebuild_projections()
    artifact_service = ArtifactService(event_store, tool_result_store, observability)
    pricing = None
    if resolved.pricing_version is not None:
        assert resolved.input_usd_per_million_tokens is not None
        assert resolved.output_usd_per_million_tokens is not None
        pricing = ModelPricing(
            version=resolved.pricing_version,
            input_usd_per_million_tokens=resolved.input_usd_per_million_tokens,
            output_usd_per_million_tokens=resolved.output_usd_per_million_tokens,
        )
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=executor,
        policy=DefaultPolicyEngine(
            auto_approve_workspace_writes=resolved.auto_approve_workspace_writes
        ),
        event_store=event_store,
        options=RunOptions(
            workspace=workspace,
            max_turns=resolved.max_turns,
            max_total_tokens=resolved.max_total_tokens,
            max_output_tokens_per_call=resolved.max_output_tokens_per_call,
            max_wall_time_seconds=resolved.max_wall_time_seconds,
            max_cost_usd=resolved.max_cost_usd,
            pricing=pricing,
            reasoning_effort=resolved.reasoning_effort,
            task_difficulty=resolved.task_difficulty,
            require_prompt_caching=resolved.require_prompt_caching,
            max_repeated_tool_calls=resolved.max_repeated_tool_calls,
            compaction_threshold_tokens=resolved.compaction_threshold_tokens,
            compaction_keep_recent_items=resolved.compaction_keep_recent_items,
            conversation_history_max_messages=resolved.conversation_history_max_messages,
            conversation_summary_segment_messages=(resolved.conversation_summary_segment_messages),
            conversation_summary_max_segments=resolved.conversation_summary_max_segments,
        ),
        context_compactor=(
            LLMContextCompactor(provider, resolved.resolved_model)
            if resolved.compaction_enabled
            else None
        ),
        token_estimator=HeuristicTokenEstimator(),
        observability=observability,
    )
    service = AgentService(runtime, event_store)
    return RuntimeContainer(
        settings=resolved,
        service=service,
        runtime=runtime,
        event_store=event_store,
        observability=observability,
        recent_spans=telemetry.recent_spans,
        projection_store=projection_store,
        artifact_service=artifact_service,
        telemetry_shutdown=telemetry.shutdown,
    )


def build_provider(settings: Settings) -> ModelProvider:
    """把字符串配置解析为实现统一 ModelProvider 的 adapter."""

    if settings.provider == "deepseek":
        # 在创建 SDK client 前失败, 给出明确配置错误且不打印 SecretStr 内容.
        if settings.deepseek_api_key is None:
            raise ValueError(
                "DeepSeek requires MY_AGENT_DEEPSEEK_API_KEY. "
                "Keep the key in the environment or an ignored .env file."
            )
        return DeepSeekResponsesProvider(settings.deepseek_api_key.get_secret_value())
    if settings.provider == "anthropic":
        if settings.anthropic_api_key is None:
            raise ValueError(
                "Anthropic requires MY_AGENT_ANTHROPIC_API_KEY. "
                "Keep the key in the environment or an ignored .env file."
            )
        return AnthropicMessagesProvider(settings.anthropic_api_key.get_secret_value())
    if settings.provider == "openai":
        if settings.openai_api_key is None:
            raise ValueError(
                "OpenAI requires OPENAI_API_KEY. "
                "Keep the key in the environment or an ignored .env file."
            )
        return OpenAIResponsesProvider(api_key=settings.openai_api_key.get_secret_value())
    if settings.provider == "compatible":
        if settings.compatible_base_url is None:
            raise ValueError("Compatible provider requires MY_AGENT_COMPATIBLE_BASE_URL.")
        return OpenAICompatibleChatProvider(
            base_url=settings.compatible_base_url,
            api_key=(
                settings.compatible_api_key.get_secret_value()
                if settings.compatible_api_key is not None
                else None
            ),
        )
    return DemoProvider()


def _resolve_browser_executable(settings: Settings) -> str | None:
    if settings.browser_executable:
        return settings.browser_executable
    if settings.sandbox_backend != "local":
        return None
    for name in ("chrome", "chromium", "msedge"):
        if executable := shutil.which(name):
            return executable
    for candidate in (
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None
