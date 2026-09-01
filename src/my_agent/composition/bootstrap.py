"""项目唯一组合根.

只有这个模块知道具体使用哪个 Provider、EventStore、Policy 和 Sandbox. 核心模块只依赖
Protocol, 因此替换 adapter 时不需要修改 AgentLoop.
"""

from __future__ import annotations

from dataclasses import dataclass

from my_agent.application.service import AgentService
from my_agent.composition.settings import Settings
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.compactor import LLMContextCompactor
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.protocol import ModelProvider
from my_agent.models.providers.deepseek import DeepSeekResponsesProvider
from my_agent.models.providers.demo import DemoProvider
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.storage.protocol import EventStore
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.builtin.command import RunCommandTool
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.builtin.files import ReadTextFileTool, WriteTextFileTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


@dataclass(slots=True)
class RuntimeContainer:
    """一次应用进程共享的已装配依赖集合."""

    settings: Settings
    service: AgentService
    runtime: AgentLoop
    event_store: EventStore

    async def close(self) -> None:
        await self.event_store.close()


async def build_container(settings: Settings | None = None) -> RuntimeContainer:
    """根据配置创建完整可运行对象图."""

    resolved = settings or Settings()
    workspace = resolved.workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)

    # 本地默认 SQLite; 将 URL 换成 postgresql+asyncpg 即可复用同一端口.
    event_store = SqlAlchemyEventStore(resolved.database_url)
    await event_store.initialize()
    raw_provider = _build_provider(resolved)
    provider = ModelGateway(
        raw_provider,
        ModelGatewayOptions(
            max_attempts=resolved.model_max_attempts,
            timeout_seconds=resolved.model_timeout_seconds,
            requests_per_minute=resolved.model_requests_per_minute,
        ),
    )

    # 工具、权限和 Sandbox 在这里组合, AgentLoop 不直接 new 具体实现.
    sandbox = LocalProcessSandbox(workspace)
    registry = ToolRegistry(
        [
            EchoTool(),
            ReadTextFileTool(),
            WriteTextFileTool(),
            RunCommandTool(sandbox),
        ]
    )
    executor = DefaultToolExecutor(registry)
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
            compaction_threshold_tokens=resolved.compaction_threshold_tokens,
            compaction_keep_recent_items=resolved.compaction_keep_recent_items,
        ),
        context_compactor=(
            LLMContextCompactor(provider, resolved.resolved_model)
            if resolved.compaction_enabled
            else None
        ),
        token_estimator=HeuristicTokenEstimator(),
    )
    service = AgentService(runtime, event_store)
    return RuntimeContainer(
        settings=resolved,
        service=service,
        runtime=runtime,
        event_store=event_store,
    )


def _build_provider(settings: Settings) -> ModelProvider:
    """把字符串配置解析为实现统一 ModelProvider 的 adapter."""

    if settings.provider == "deepseek":
        # 在创建 SDK client 前失败, 给出明确配置错误且不打印 SecretStr 内容.
        if settings.deepseek_api_key is None:
            raise ValueError(
                "DeepSeek requires MY_AGENT_DEEPSEEK_API_KEY. "
                "Keep the key in the environment or an ignored .env file."
            )
        return DeepSeekResponsesProvider(settings.deepseek_api_key.get_secret_value())
    if settings.provider == "openai":
        return OpenAIResponsesProvider()
    return DemoProvider()
