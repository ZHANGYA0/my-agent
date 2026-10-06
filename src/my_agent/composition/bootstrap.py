"""项目唯一组合根: 把配置转换成完整可运行的对象图。

验收脚本首先调用这里的 ``build_container``。建议按函数从上到下阅读, 它依次完成:

1. 解析 Settings, 创建工作区和 Telemetry;
2. 初始化 SQLAlchemy 事实事件库;
3. 创建一个或多个模型 Provider, 并在外层包上可靠性网关和可选路由器;
4. 创建 Sandbox、工具注册表、工具执行器与权限策略;
5. 给事实库包上投影、指标和审计装饰器, 并从事实事件重建查询投影;
6. 把以上依赖注入 AgentLoop, 再用 AgentService 包成普通请求/响应接口;
7. 返回 ApplicationComponents, 统一管理这些对象的生命周期。

只有这个模块知道具体使用哪个 Provider、EventStore、Policy 和 Sandbox。核心模块只依赖
Protocol, 因此替换厂商、数据库或执行环境时不需要修改 AgentLoop。
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from my_agent.application.service import AgentService
from my_agent.artifacts.service import ArtifactService
from my_agent.composition.database import ensure_database_parent, resolve_database_url
from my_agent.composition.settings import Settings
from my_agent.composition.user_config import system_home
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.compactor import LLMContextCompactor
from my_agent.context.instructions import InstructionAssembler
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
from my_agent.projects.service import ProjectService
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.sandbox.container import DockerContainerSandbox
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import SandboxBackend
from my_agent.sources.service import SourceService
from my_agent.storage.projecting_store import ProjectingEventStore
from my_agent.storage.projection_protocol import ProjectionStore
from my_agent.storage.protocol import EventStore
from my_agent.storage.sqlalchemy_projections import SqlAlchemyProjectionStore
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.adapters.sandbox_browser import SandboxedChromiumBrowser
from my_agent.tools.adapters.searxng_search import SearxngSearchClient
from my_agent.tools.adapters.stdio_mcp import StdioMcpClient
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.builtin.command import RunCommandTool, RunHighRiskCommandTool
from my_agent.tools.builtin.download import WebDownloadTool
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.builtin.files import InspectFileTool, ReadTextFileTool, WriteTextFileTool
from my_agent.tools.builtin.git import InspectGitChangesTool
from my_agent.tools.builtin.mcp import McpCallTool, McpListToolsTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.builtin.search import WebSearchTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.builtin.workspace import ListWorkspaceFilesTool, SearchWorkspaceTextTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import AgentTool
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore
from my_agent.tools.secrets import InMemorySecretResolver


@dataclass(slots=True)
class ApplicationComponents:
    """一次应用进程共享的已装配依赖集合。

    ``service`` 供普通 HTTP/CLI 调用, ``runtime`` 供 SSE/WebSocket 直接消费事件流,
    ``event_store`` 供调试和查询事实。它们不是三套实现, 而是同一对象图的不同入口。
    """

    settings: Settings
    service: AgentService
    runtime: AgentLoop
    event_store: EventStore
    observability: Observability
    recent_spans: RecentSpanStore = field(default_factory=RecentSpanStore)
    projection_store: ProjectionStore | None = None
    artifact_service: ArtifactService | None = None
    project_service: ProjectService | None = None
    source_service: SourceService | None = None
    telemetry_shutdown: Callable[[], None] | None = None

    async def close(self) -> None:
        """按依赖生命周期关闭数据库连接和 Telemetry 后台导出器。"""

        await self.event_store.close()
        if self.telemetry_shutdown is not None:
            await asyncio.to_thread(self.telemetry_shutdown)


RuntimeContainer = ApplicationComponents
"""Deprecated compatibility alias for :class:`ApplicationComponents`."""


async def build_container(settings: Settings | None = None) -> ApplicationComponents:
    """根据配置创建完整可运行对象图。

    该函数只做装配, 不执行 Agent Run。返回后, 调用方可以选择 ``container.service`` 的
    聚合接口, 或 ``container.runtime`` 的流式接口; 两者最终共享同一个 EventStore。
    """

    # 第一阶段: 解析配置并准备运行目录。后续 adapter 都只读取这个不可变配置快照。
    resolved = settings or Settings()
    workspace = resolved.workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    database_url = resolve_database_url(resolved.database_url)
    ensure_database_parent(database_url)
    telemetry = build_telemetry(
        TelemetryOptions(
            service_name=resolved.telemetry_service_name,
            service_version=resolved.telemetry_service_version,
            environment=resolved.telemetry_environment,
            sample_ratio=resolved.telemetry_sample_ratio,
            audit_console_enabled=resolved.telemetry_audit_console_enabled,
        )
    )

    # 第二阶段: 创建事实存储。先执行迁移, 保证后续 append/load 面对最新表结构。
    # 本地默认 SQLite; 将 URL 换成 postgresql+asyncpg 即可复用同一 EventStore 端口。
    source_event_store = SqlAlchemyEventStore(database_url)
    await source_event_store.initialize()
    gateway_options = ModelGatewayOptions(
        max_attempts=resolved.model_max_attempts,
        timeout_seconds=resolved.model_timeout_seconds,
        requests_per_minute=resolved.model_requests_per_minute,
    )

    # 第三阶段: 创建模型调用链。
    # 有 model_routes 时, 每个候选先包一层 ModelGateway, 再由 RoutedModelProvider 选路;
    # 无路由目录时只保留单 Provider 网关。AgentLoop 永远只看到统一 ModelProvider 协议。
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
            default_context_window_tokens=resolved.model_context_window_tokens,
            default_max_input_tokens=resolved.model_max_input_tokens,
            default_context_window_is_input_only=resolved.model_context_window_is_input_only,
        )
    else:
        provider = ModelGateway(build_provider(resolved), gateway_options)

    # 第四阶段: 创建工具执行链。Sandbox 决定命令在哪里运行, ObservedSandboxBackend 只添加
    # 观测, 不改变结果; 工具注册表描述能力, 执行器负责按名称调用具体工具。
    tool_result_store = LocalToolResultStore(
        workspace / ".my-agent" / "artifacts",
        legacy_root=workspace / ".my-agent" / "tool-results",
        max_capture_bytes=resolved.tool_result_capture_max_bytes,
    )
    raw_sandbox: SandboxBackend
    if resolved.sandbox_backend == "container":
        raw_sandbox = DockerContainerSandbox(
            workspace,
            image=resolved.sandbox_container_image,
            docker_executable=resolved.sandbox_container_runtime,
            result_store=tool_result_store,
        )
    else:
        raw_sandbox = LocalProcessSandbox(workspace, result_store=tool_result_store)
    sandbox: SandboxBackend = ObservedSandboxBackend(
        raw_sandbox,
        backend_name=resolved.sandbox_backend,
        observability=telemetry.observability,
    )
    secret_resolver = InMemorySecretResolver(resolved.secret_definitions)
    web_client = HttpxWebClient(
        allow_private_networks=resolved.allow_private_network_tools,
        allowed_domains=tuple(resolved.network_allowed_domains),
    )
    tools: list[AgentTool] = [
        EchoTool(),
        InspectFileTool(),
        InspectGitChangesTool(sandbox),
        ListWorkspaceFilesTool(),
        ReadTextFileTool(),
        SearchWorkspaceTextTool(),
        WriteTextFileTool(),
        RunCommandTool(sandbox),
        RunHighRiskCommandTool(sandbox),
        ReadToolResultTool(tool_result_store, source_event_store),
        SearchToolResultTool(tool_result_store, source_event_store),
        WebFetchTool(web_client, secret_resolver),
        WebDownloadTool(web_client),
    ]
    if resolved.web_search_endpoint is not None:
        tools.append(
            WebSearchTool(
                SearxngSearchClient(
                    resolved.web_search_endpoint,
                    allow_private_networks=resolved.allow_private_network_tools,
                    allowed_domains=tuple(resolved.network_allowed_domains),
                )
            )
        )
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
        automation_runtime = _resolve_browser_automation_runtime(resolved)
        if automation_runtime is not None:
            tools.append(
                BrowserInteractTool(
                    SandboxedChromiumInteraction(
                        sandbox,
                        browser_executable,
                        automation_runtime,
                        allow_private_networks=resolved.allow_private_network_tools,
                        allowed_domains=tuple(resolved.network_allowed_domains),
                    ),
                    secret_resolver,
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
    token_estimator = HeuristicTokenEstimator()
    executor = DefaultToolExecutor(
        registry,
        result_store=tool_result_store,
        artifact_store=tool_result_store,
        token_estimator=token_estimator,
    )

    # 第五阶段: 把 SQL 事实库装饰成运行时使用的 EventStore。
    # append 顺序是“先持久化事实, 再尽力更新指标/审计/查询投影”; 后者失败不能撤销事实。
    observability = telemetry.observability
    projection_store = SqlAlchemyProjectionStore(source_event_store.engine)
    event_store = ProjectingEventStore(
        source_event_store,
        projection_store,
        observability=observability,
        audit=telemetry.audit,
    )
    # 投影不是事实源; 共享系统库启动时只按 cursor 幂等追赶, 避免多个工作区进程并发启动时
    # 互相清空查询表。显式全量 rebuild 仍保留给维修和验证使用。
    await event_store.synchronize_projections()
    artifact_service = ArtifactService(event_store, tool_result_store, observability)
    project_service = ProjectService(
        event_store,
        tool_result_store,
        workspace,
        max_attachment_bytes=resolved.project_attachment_max_bytes,
        observability=observability,
    )
    source_service = SourceService(event_store)
    pricing = None
    if resolved.pricing_version is not None:
        assert resolved.input_usd_per_million_tokens is not None
        assert resolved.output_usd_per_million_tokens is not None
        pricing = ModelPricing(
            version=resolved.pricing_version,
            input_usd_per_million_tokens=resolved.input_usd_per_million_tokens,
            output_usd_per_million_tokens=resolved.output_usd_per_million_tokens,
        )
    # 第六阶段: 注入 Runtime 所需的全部端口和确定性边界。这里之后才形成可执行 Agent。
    # 路由器提供当前选中路线的预算, 并在 fallback 发送前检查该路线自己的限制。
    context_window = resolved.model_context_window_tokens
    output_reservation = resolved.max_output_tokens_per_call or 4_096
    input_limit = resolved.model_max_input_tokens
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(max_output_tokens=output_reservation),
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
            context_management_v2=True,
            model_context_window_tokens=context_window,
            model_max_input_tokens=input_limit,
            model_context_window_is_input_only=resolved.model_context_window_is_input_only,
        ),
        context_compactor=(
            LLMContextCompactor(
                provider,
                resolved.resolved_model,
                max_output_tokens=resolved.compaction_max_output_tokens,
            )
            if resolved.compaction_enabled
            else None
        ),
        instruction_assembler=InstructionAssembler(
            global_file=system_home() / "AGENTS.md"
        ),
        token_estimator=token_estimator,
        observability=observability,
    )

    # AgentService 只是消费 Runtime 事件流并读取最终投影, 不拥有另一份状态。
    service = AgentService(runtime, event_store)
    return ApplicationComponents(
        settings=resolved,
        service=service,
        runtime=runtime,
        event_store=event_store,
        observability=observability,
        recent_spans=telemetry.recent_spans,
        projection_store=projection_store,
        artifact_service=artifact_service,
        project_service=project_service,
        source_service=source_service,
        telemetry_shutdown=telemetry.shutdown,
    )


def build_provider(settings: Settings) -> ModelProvider:
    """把字符串配置解析为实现统一 ModelProvider 的厂商 adapter。

    这里负责密钥和 endpoint 选择; 重试、超时、限流由外层 ModelGateway 负责, 模型路由由
    RoutedModelProvider 负责, 二者不要混入厂商请求格式适配器。
    """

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


def _resolve_browser_automation_runtime(settings: Settings) -> str | None:
    if settings.browser_automation_runtime:
        return settings.browser_automation_runtime
    if settings.sandbox_backend != "local":
        return None
    return shutil.which("node")
