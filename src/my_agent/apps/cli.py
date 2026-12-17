"""供开发者和本地用户使用的命令行 adapter."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

import typer

from my_agent.application.workspace import resolve_workspace_root
from my_agent.composition.database import resolve_database_url
from my_agent.composition.model_catalog import load_model_catalog
from my_agent.composition.settings import Settings
from my_agent.domain.models import (
    ApprovalDecision,
    ApprovalScope,
    ModelPricing,
    RunBudget,
    RunStatus,
)
from my_agent.tools.protocol import ToolExecutionContext

if TYPE_CHECKING:
    from my_agent.composition.bootstrap import ApplicationComponents
    from my_agent.tools.adapters.browser_sessions import BrowserSessions


async def build_container(
    settings: Settings | None = None,
    *,
    shared_browser_sessions: BrowserSessions | None = None,
) -> ApplicationComponents:
    """Load the application implementation only for commands that need it."""
    from my_agent.composition.bootstrap import build_container as build

    if shared_browser_sessions is not None:
        return await build(settings, shared_browser_sessions=shared_browser_sessions)
    return await build(settings)


app = typer.Typer(
    help="Transparent self-developed local Agent.",
    invoke_without_command=True,
    no_args_is_help=False,
)


def _launch_tui(workspace: Path | None, provider: str | None, model: str | None) -> None:
    from my_agent.apps.tui import ModelBinding, ModelOption, run_terminal_agent

    selection: dict[str, object] = {}
    if provider is not None:
        selection["provider"] = provider
    if model is not None:
        selection["model"] = model
    base = Settings(**selection)  # type: ignore[arg-type]
    resolved_workspace = resolve_workspace_root(workspace or base.workspace)
    state_dir = resolved_workspace / ".my-agent"
    state_dir.mkdir(parents=True, exist_ok=True)

    async def execute() -> None:
        overrides: dict[str, object] = {
            "workspace": resolved_workspace,
            "database_url": resolve_database_url(base.database_url),
            # 本地交互入口始终要求用户审阅 workspace 写入; Prompt 不能覆盖此策略.
            "auto_approve_workspace_writes": False,
        }
        if provider is not None:
            overrides["provider"] = provider
        if model is not None:
            overrides["model"] = model
        settings = Settings(**overrides)  # type: ignore[arg-type]
        container = await build_container(settings)
        bindings = {ModelOption(settings.provider, settings.resolved_model): container}

        async def select_model(option: ModelOption) -> ModelBinding:
            if option.provider == "router" and settings.model_routes and option.model == "auto":
                return ModelBinding(container.service, container.observability)
            selected = bindings.get(option)
            if selected is None:
                selected_settings = settings.with_model(option.provider, option.model)
                if container.browser_sessions is not None:
                    selected = await build_container(
                        selected_settings,
                        shared_browser_sessions=container.browser_sessions,
                    )
                else:
                    selected = await build_container(selected_settings)
                bindings[option] = selected
            return ModelBinding(selected.service, selected.observability)

        try:
            await run_terminal_agent(
                container.service,
                container.observability,
                workspace=resolved_workspace,
                state_dir=state_dir,
                model=settings.resolved_model,
                instructions=settings.instructions,
                provider=settings.provider,
                models=tuple(
                    ModelOption(name, entry.id)
                    for name, definition in settings.model_catalog.providers.items()
                    for entry in definition.models
                ),
                select_model=select_model,
            )
        finally:
            # Old bindings remain available for retry/recovery with their original model.
            for selected in reversed(list(bindings.values())):
                await selected.close()

    asyncio.run(execute())


@app.callback(invoke_without_command=True)
def main(
    context: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option(help="Local workspace root.", exists=True, file_okay=False, resolve_path=True),
    ] = None,
    provider: Annotated[
        str | None,
        typer.Option(help="Built-in provider or a provider name from ~/.my-agent/models.json."),
    ] = None,
    model: Annotated[str | None, typer.Option(help="Provider model name.")] = None,
) -> None:
    """不带子命令时启动本地交互式 TUI。"""

    if context.invoked_subcommand is None and not context.resilient_parsing:
        _launch_tui(workspace, provider, model)


@app.command("tui")
def tui_command(
    workspace: Annotated[
        Path | None,
        typer.Option(help="Local workspace root.", exists=True, file_okay=False, resolve_path=True),
    ] = None,
    provider: Annotated[
        str | None,
        typer.Option(help="Built-in provider or a provider name from ~/.my-agent/models.json."),
    ] = None,
    model: Annotated[str | None, typer.Option(help="Provider model name.")] = None,
) -> None:
    """显式启动本地交互式 TUI。"""

    _launch_tui(workspace, provider, model)


def _budget_override(
    settings: Settings,
    *,
    max_total_tokens: int | None,
    max_output_tokens: int | None,
    max_wall_time_seconds: float | None,
    max_cost_usd: float | None,
    reasoning_effort: str | None,
    task_difficulty: str | None,
    require_prompt_caching: bool,
    max_repeated_tool_calls: int | None,
) -> RunBudget | None:
    if (
        all(
            value is None
            for value in (
                max_total_tokens,
                max_output_tokens,
                max_wall_time_seconds,
                max_cost_usd,
                reasoning_effort,
                task_difficulty,
                max_repeated_tool_calls,
            )
        )
        and not require_prompt_caching
    ):
        return None
    pricing = None
    if settings.pricing_version is not None:
        assert settings.input_usd_per_million_tokens is not None
        assert settings.output_usd_per_million_tokens is not None
        pricing = ModelPricing(
            version=settings.pricing_version,
            input_usd_per_million_tokens=settings.input_usd_per_million_tokens,
            output_usd_per_million_tokens=settings.output_usd_per_million_tokens,
        )
    values: dict[str, Any] = {
        "max_turns": settings.max_turns,
        "max_total_tokens": max_total_tokens or settings.max_total_tokens,
        "max_output_tokens_per_call": max_output_tokens or settings.max_output_tokens_per_call,
        "max_wall_time_seconds": max_wall_time_seconds or settings.max_wall_time_seconds,
        "terminal_synthesis_enabled": settings.terminal_synthesis_enabled,
        "max_cost_usd": (
            Decimal(str(max_cost_usd)) if max_cost_usd is not None else settings.max_cost_usd
        ),
        "pricing": pricing,
        "reasoning_effort": reasoning_effort or settings.reasoning_effort,
        "task_difficulty": task_difficulty or settings.task_difficulty,
        "require_prompt_caching": (require_prompt_caching or settings.require_prompt_caching),
        "max_repeated_tool_calls": max_repeated_tool_calls or settings.max_repeated_tool_calls,
    }
    return RunBudget.model_validate(values)


@app.command("skills")
def list_skills(
    name: Annotated[str | None, typer.Argument(help="Optional skill name to inspect.")] = None,
    workspace: Annotated[
        Path | None,
        typer.Option(help="Local workspace root.", exists=True, file_okay=False, resolve_path=True),
    ] = None,
) -> None:
    """列出本地 Skill; 提供名称时显示正文, 不调用模型。"""
    from my_agent.composition.user_config import system_home
    from my_agent.skills.catalog import discover_skills

    catalog = discover_skills(
        resolve_workspace_root(workspace or Settings().workspace),
        user_root=system_home() / "skills",
    )
    for diagnostic in catalog.diagnostics:
        typer.echo(f"Skipped: {diagnostic}", err=True)
    if name is not None:
        skill = next((item for item in catalog.skills if item.name == name), None)
        if skill is None:
            typer.echo(f"Skill {name!r} not found.", err=True)
            raise typer.Exit(code=1)
        typer.echo(f"{skill.name} ({skill.scope})\n{skill.path}\n\n{skill.content}")
    elif catalog.skills:
        for skill in catalog.skills:
            typer.echo(f"{skill.name} ({skill.scope})  {skill.description}\n  {skill.path}")
    else:
        typer.echo(
            "No skills. Add .agents/skills/<name>/SKILL.md or ~/.my-agent/skills/<name>/SKILL.md."
        )


@app.command("models")
def list_models() -> None:
    """列出 ~/.my-agent/models.json 中的模型, 不请求远端接口。"""
    catalog = load_model_catalog()
    if not catalog.providers:
        typer.echo("No custom models. Configure ~/.my-agent/models.json.")
    for name, entry in catalog.providers.items():
        typer.echo(f"{name} ({entry.api})")
        for model in entry.models:
            typer.echo(
                f"  {model.id}  input={','.join(model.input)}  "
                f"context={model.context_window_tokens}  "
                f"maxTokens={model.max_output_tokens}"
            )


@app.command()
def capabilities() -> None:
    """显示当前 Provider adapter 已实际实现的模型能力。"""

    async def execute() -> None:
        container = await build_container()
        try:
            declared = container.runtime.model_capabilities
            provider_name = (
                "router"
                if getattr(container.settings, "model_routes", [])
                else container.settings.provider
            )
            typer.echo(f"provider: {provider_name}")
            typer.echo(f"default_model: {container.settings.resolved_model}")
            for name, enabled in declared.model_dump().items():
                typer.echo(f"{name}: {str(enabled).lower()}")
        finally:
            await container.close()

    asyncio.run(execute())


@app.command()
def run(
    prompt: str = typer.Argument(..., help="Task or message for the Agent."),
    provider: str | None = typer.Option(
        None, help="Built-in provider or a provider name from ~/.my-agent/models.json."
    ),
    model: str | None = typer.Option(None, help="Provider model name."),
    max_total_tokens: int | None = typer.Option(None, min=1),
    max_output_tokens: int | None = typer.Option(None, min=1),
    max_wall_time_seconds: float | None = typer.Option(None, min=0.001),
    max_cost_usd: float | None = typer.Option(None, min=0.000001),
    reasoning_effort: str | None = typer.Option(None, help="minimal, low, medium, or high"),
    task_difficulty: str | None = typer.Option(None, help="simple, standard, or complex"),
    require_prompt_caching: bool = typer.Option(False),
    max_repeated_tool_calls: int | None = typer.Option(None, min=2, max=20),
    show_events: bool = typer.Option(False, help="Print the persisted event sequence."),
) -> None:
    """启动一次 run, 输出最终状态、审批提示和可选事件序列."""

    async def execute() -> None:
        # CLI 参数只覆盖用户显式提供的值, 其余继续使用环境配置.
        overrides: dict[str, str] = {}
        if provider:
            overrides["provider"] = provider
        if model:
            overrides["model"] = model
        settings = Settings(**overrides)  # type: ignore[arg-type]
        container = await build_container(settings)
        try:
            view = await container.service.start(
                prompt,
                model=settings.resolved_model,
                instructions=settings.instructions,
                budget=_budget_override(
                    settings,
                    max_total_tokens=max_total_tokens,
                    max_output_tokens=max_output_tokens,
                    max_wall_time_seconds=max_wall_time_seconds,
                    max_cost_usd=max_cost_usd,
                    reasoning_effort=reasoning_effort,
                    task_difficulty=task_difficulty,
                    require_prompt_caching=require_prompt_caching,
                    max_repeated_tool_calls=max_repeated_tool_calls,
                ),
            )
            typer.echo(f"conversation_id: {view.state.conversation_id}")
            typer.echo(f"run_id: {view.state.run_id}")
            typer.echo(f"status: {view.state.status.value}")
            if view.state.output:
                typer.echo(view.state.output)
            if show_events:
                # 事件序列是判断真实工具闭环是否发生的直接证据.
                typer.echo("events:")
                for event in view.events:
                    typer.echo(f"  {event.sequence:02d} {event.type.value}")
            if view.state.status == RunStatus.PAUSED and view.state.pending_tool_call:
                if view.state.pending_action_preview is not None:
                    typer.echo(f"action: {view.state.pending_action_preview.summary}")
                    if view.state.pending_action_preview.diff:
                        typer.echo(view.state.pending_action_preview.diff)
                typer.echo(f"等待批准: my-agent resume {view.state.run_id} --decision approve")
            if view.state.status == RunStatus.WAITING_USER:
                typer.echo(f"等待网页人工操作: my-agent browser {view.state.run_id} --action show")
                typer.echo(f"操作完成后: my-agent browser {view.state.run_id} --action continue")
        finally:
            await container.close()

    asyncio.run(execute())


@app.command()
def resume(
    run_id: UUID,
    decision: Annotated[ApprovalDecision, typer.Option(help="approve or deny")],
    scope: Annotated[
        ApprovalScope, typer.Option(help="once, conversation (tool), conversation_all (R1/R2)")
    ] = ApprovalScope.ONCE,
) -> None:
    """批准或拒绝正在等待的工具调用, 然后继续原 run."""

    async def execute() -> None:
        container = await build_container()
        try:
            pending = await container.service.get(run_id)
            digest = (
                pending.state.pending_action_preview.action_digest
                if pending.state.pending_action_preview is not None
                else None
            )
            view = await container.service.resume(
                run_id,
                decision,
                action_digest=digest,
                scope=scope,
            )
            typer.echo(f"status: {view.state.status.value}")
            if view.state.pending_action_preview is not None:
                typer.echo(f"action: {view.state.pending_action_preview.summary}")
                typer.echo("A second confirmation is required for this R3 action.")
            if view.state.output:
                typer.echo(view.state.output)
        finally:
            await container.close()

    asyncio.run(execute())


@app.command("browser")
def browser_control(run_id: UUID, action: str = typer.Option("show")) -> None:
    """show/continue/cancel a browser handoff; close releases a terminal run's browser."""
    if action not in {"show", "continue", "cancel", "close"}:
        raise typer.BadParameter("action must be show, continue, cancel, or close")

    async def execute() -> None:
        container = await build_container()
        try:
            view = await container.service.get(run_id)
            sessions = container.browser_sessions
            if sessions is None:
                raise ValueError(
                    "Shared browser backend is unavailable (requires Chrome and Node)."
                )
            context = ToolExecutionContext(
                run_id=run_id,
                conversation_id=view.state.conversation_id,
                workspace=(container.settings.workspace / view.state.workspace_path).resolve(),
            )
            request = view.state.pending_human_input
            if action in {"show", "continue", "cancel"} and request is None:
                raise ValueError("Run is not waiting for browser handoff.")
            if action == "show":
                assert request is not None
                await sessions.handoff(context, str(request["request"]["page_id"]))
                typer.echo("浏览器已显示. 完成操作后使用 --action continue, 或 --action cancel.")
            elif action == "continue":
                view = await container.service.continue_human(run_id)
                typer.echo(f"status: {view.state.status.value}")
                if view.state.output:
                    typer.echo(view.state.output)
            elif action == "cancel":
                await container.service.cancel(run_id)
                await sessions.close(context)
                typer.echo("已取消运行并关闭专用浏览器. 配置目录保留.")
            else:
                if view.state.status not in {
                    RunStatus.COMPLETED,
                    RunStatus.FAILED,
                    RunStatus.CANCELLED,
                }:
                    raise ValueError(
                        "Close requires a terminal run; cancel a pending handoff first."
                    )
                await sessions.close(context)
                typer.echo("浏览器已关闭. 配置目录保留.")
        finally:
            await container.close()

    asyncio.run(execute())


@app.command()
def recover(run_id: UUID) -> None:
    """继续一个进程中断后仍为 running 的 run."""

    async def execute() -> None:
        container = await build_container()
        try:
            view = await container.service.recover(run_id)
            typer.echo(f"status: {view.state.status.value}")
            if view.state.output:
                typer.echo(view.state.output)
        finally:
            await container.close()

    asyncio.run(execute())


@app.command()
def steer(
    run_id: UUID,
    prompt: str = typer.Argument(..., help="Correction to apply at the next safe point."),
) -> None:
    """向活动 Run 排队纠偏, 不改变工具审批或已开始的副作用。"""

    async def execute() -> None:
        container = await build_container()
        try:
            event = await container.service.steer(run_id, prompt)
            typer.echo(f"run_id: {event.run_id}")
            typer.echo(f"steering_request_id: {event.id}")
            typer.echo("status: queued")
        finally:
            await container.close()

    asyncio.run(execute())


@app.command()
def retry(run_id: UUID) -> None:
    """以相同输入、模型和指令创建新的安全重试 Run。"""

    async def execute() -> None:
        container = await build_container()
        try:
            view = await container.service.retry(run_id)
            typer.echo(f"conversation_id: {view.state.conversation_id}")
            typer.echo(f"run_id: {view.state.run_id}")
            typer.echo(f"retry_of_run_id: {view.state.retry_of_run_id}")
            typer.echo(f"status: {view.state.status.value}")
            if view.state.output:
                typer.echo(view.state.output)
        finally:
            await container.close()

    asyncio.run(execute())


@app.command()
def undo(conversation_id: UUID) -> None:
    """撤销最新无工具 Run 的后续上下文影响, 不删除历史。"""

    async def execute() -> None:
        container = await build_container()
        try:
            view = await container.service.undo(conversation_id)
            typer.echo(f"conversation_id: {view.conversation.conversation_id}")
            typer.echo(f"undone_run_id: {view.conversation.undone_run_ids[-1]}")
            typer.echo("status: completed")
        finally:
            await container.close()

    asyncio.run(execute())


@app.command("revoke-authorization")
def revoke_authorization(conversation_id: UUID, grant_event_id: UUID) -> None:
    """撤销一项会话授权, 不删除原始授权事实。"""

    async def execute() -> None:
        container = await build_container()
        try:
            await container.service.revoke_authorization(conversation_id, grant_event_id)
            typer.echo(f"conversation_id: {conversation_id}")
            typer.echo(f"revoked_grant_event_id: {grant_event_id}")
            typer.echo("status: completed")
        finally:
            await container.close()

    asyncio.run(execute())


@app.command("follow-up")
def follow_up(
    conversation_id: UUID,
    prompt: str = typer.Argument(..., help="Next message for the existing conversation."),
    model: str | None = typer.Option(None, help="Model for the new run."),
    max_total_tokens: int | None = typer.Option(None, min=1),
    max_output_tokens: int | None = typer.Option(None, min=1),
    max_wall_time_seconds: float | None = typer.Option(None, min=0.001),
    max_cost_usd: float | None = typer.Option(None, min=0.000001),
    reasoning_effort: str | None = typer.Option(None, help="minimal, low, medium, or high"),
    task_difficulty: str | None = typer.Option(None, help="simple, standard, or complex"),
    require_prompt_caching: bool = typer.Option(False),
    max_repeated_tool_calls: int | None = typer.Option(None, min=2, max=20),
) -> None:
    """向已有会话追加消息, 并以新的 Run 安全继续."""

    async def execute() -> None:
        overrides = {"model": model} if model else {}
        settings = Settings(**overrides)  # type: ignore[arg-type]
        container = await build_container(settings)
        try:
            view = await container.service.follow_up(
                conversation_id,
                prompt,
                model=settings.resolved_model,
                instructions=settings.instructions,
                budget=_budget_override(
                    settings,
                    max_total_tokens=max_total_tokens,
                    max_output_tokens=max_output_tokens,
                    max_wall_time_seconds=max_wall_time_seconds,
                    max_cost_usd=max_cost_usd,
                    reasoning_effort=reasoning_effort,
                    task_difficulty=task_difficulty,
                    require_prompt_caching=require_prompt_caching,
                    max_repeated_tool_calls=max_repeated_tool_calls,
                ),
            )
            typer.echo(f"conversation_id: {view.state.conversation_id}")
            typer.echo(f"run_id: {view.state.run_id}")
            typer.echo(f"status: {view.state.status.value}")
            if view.state.output:
                typer.echo(view.state.output)
        finally:
            await container.close()

    asyncio.run(execute())


@app.command("search-conversations")
def search_conversations(
    query: str = typer.Argument(..., help="Text contained in visible conversation messages."),
    limit: int = typer.Option(20, min=1, max=100),
    include_restricted: bool = typer.Option(False, help="Explicitly include restricted messages."),
) -> None:
    """搜索可重建消息投影, 默认排除 restricted 正文。"""

    async def execute() -> None:
        container = await build_container()
        try:
            store = container.projection_store
            if store is None:
                raise typer.BadParameter("Query projection is unavailable.")
            hits = await store.search_conversations(
                query,
                limit=limit,
                include_restricted=include_restricted,
            )
            for hit in hits:
                typer.echo(
                    f"{hit.conversation_id}\t{hit.run_id}\t{hit.role}\t"
                    f"{hit.sensitivity.value}\t{hit.snippet}"
                )
        finally:
            await container.close()

    asyncio.run(execute())


@app.command("timeline")
def timeline(
    conversation_id: UUID,
    include_restricted: bool = typer.Option(False, help="Explicitly include restricted events."),
) -> None:
    """按事实顺序输出会话事件时间线。"""

    async def execute() -> None:
        container = await build_container()
        try:
            events = await container.event_store.load_conversation(conversation_id)
            for event in events:
                if event.sensitivity.value == "restricted" and not include_restricted:
                    continue
                typer.echo(
                    f"{event.occurred_at.isoformat()}\t{event.run_id}\t"
                    f"{event.sequence}\t{event.type.value}"
                )
        finally:
            await container.close()

    asyncio.run(execute())


@app.command("artifacts")
def artifacts(
    conversation_id: UUID,
    include_restricted: bool = typer.Option(False, help="Explicitly include restricted artifacts."),
) -> None:
    """列出会话引用的内容寻址 Artifact。"""

    async def execute() -> None:
        container = await build_container()
        try:
            store = container.projection_store
            if store is None:
                raise typer.BadParameter("Artifact projection is unavailable.")
            records = await store.list_artifacts(
                conversation_id,
                include_restricted=include_restricted,
            )
            for record in records:
                typer.echo(
                    f"{record.artifact_id}\t{record.total_bytes}\t"
                    f"{record.media_type}\t{record.filename}"
                )
        finally:
            await container.close()

    asyncio.run(execute())


@app.command()
def observe() -> None:
    """启动本机 Phoenix 观测界面。按 Ctrl+C 退出。"""
    import os
    import shutil
    import subprocess

    from my_agent.observability.phoenix import local_url

    uvx = shutil.which("uvx")
    if not uvx:
        raise typer.BadParameter("请先安装 uv 或单独运行 Phoenix 服务。")
    settings = Settings()
    if not settings.phoenix_enabled:
        typer.echo("当前配置已关闭新 Trace 导出。仅查看已存数据。")
    typer.echo(f"Phoenix · {local_url(settings.phoenix_port)}")
    # Ignore ambient Phoenix cloud/database settings and provider credentials.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("PHOENIX_") and not k.endswith("_API_KEY")
    }
    env.update(
        PHOENIX_HOST="127.0.0.1",
        PHOENIX_PORT=str(settings.phoenix_port),
        PHOENIX_GRPC_PORT="0",
        PHOENIX_TELEMETRY_ENABLED="false",
        PHOENIX_ENABLE_MCP_SERVER="false",
        PYTHONUTF8="1",
    )
    try:
        result = subprocess.run(
            [uvx, "--from", "arize-phoenix==23.0.0", "phoenix", "serve"],
            env=env,
        )
    except KeyboardInterrupt:
        return
    raise typer.Exit(result.returncode)


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 8000,
    reload: bool = False,
) -> None:
    """启动 FastAPI 后端; 前端可通过 REST/NDJSON/SSE 独立连接."""
    import uvicorn

    settings = Settings()
    if host not in {"127.0.0.1", "::1", "localhost"} and settings.api_bearer_token is None:
        raise typer.BadParameter("Non-loopback API binding requires MY_AGENT_API_BEARER_TOKEN.")
    uvicorn.run("my_agent.apps.api:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    app()
