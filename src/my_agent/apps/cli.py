"""供开发者和本地用户使用的命令行 adapter."""

from __future__ import annotations

import asyncio
from typing import Annotated
from uuid import UUID

import typer

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.models import ApprovalDecision, RunBudget, RunStatus

app = typer.Typer(help="Transparent self-developed Agent Runtime.", no_args_is_help=True)


@app.command()
def capabilities() -> None:
    """显示当前 Provider adapter 已实际实现的模型能力。"""

    async def execute() -> None:
        container = await build_container()
        try:
            declared = container.runtime.model_capabilities
            typer.echo(f"provider: {container.settings.provider}")
            typer.echo(f"default_model: {container.settings.resolved_model}")
            for name, enabled in declared.model_dump().items():
                typer.echo(f"{name}: {str(enabled).lower()}")
        finally:
            await container.close()

    asyncio.run(execute())


@app.command()
def run(
    prompt: str = typer.Argument(..., help="Task or message for the Agent."),
    provider: str | None = typer.Option(None, help="demo, openai, or deepseek"),
    model: str | None = typer.Option(None, help="Provider model name."),
    max_total_tokens: int | None = typer.Option(None, min=1),
    max_output_tokens: int | None = typer.Option(None, min=1),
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
                budget=(
                    RunBudget(
                        max_turns=settings.max_turns,
                        max_total_tokens=(
                            max_total_tokens
                            if max_total_tokens is not None
                            else settings.max_total_tokens
                        ),
                        max_output_tokens_per_call=(
                            max_output_tokens
                            if max_output_tokens is not None
                            else settings.max_output_tokens_per_call
                        ),
                    )
                    if max_total_tokens is not None or max_output_tokens is not None
                    else None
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
                typer.echo(f"等待批准: my-agent resume {view.state.run_id} --decision approve")
        finally:
            await container.close()

    asyncio.run(execute())


@app.command()
def resume(
    run_id: UUID,
    decision: Annotated[ApprovalDecision, typer.Option(help="approve or deny")],
) -> None:
    """批准或拒绝正在等待的工具调用, 然后继续原 run."""

    async def execute() -> None:
        container = await build_container()
        try:
            view = await container.service.resume(run_id, decision)
            typer.echo(f"status: {view.state.status.value}")
            if view.state.output:
                typer.echo(view.state.output)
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


@app.command("follow-up")
def follow_up(
    conversation_id: UUID,
    prompt: str = typer.Argument(..., help="Next message for the existing conversation."),
    model: str | None = typer.Option(None, help="Model for the new run."),
    max_total_tokens: int | None = typer.Option(None, min=1),
    max_output_tokens: int | None = typer.Option(None, min=1),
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
                budget=(
                    RunBudget(
                        max_turns=settings.max_turns,
                        max_total_tokens=(
                            max_total_tokens
                            if max_total_tokens is not None
                            else settings.max_total_tokens
                        ),
                        max_output_tokens_per_call=(
                            max_output_tokens
                            if max_output_tokens is not None
                            else settings.max_output_tokens_per_call
                        ),
                    )
                    if max_total_tokens is not None or max_output_tokens is not None
                    else None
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


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 8000,
    reload: bool = False,
) -> None:
    """启动 FastAPI 后端; 前端可通过 REST/NDJSON/SSE 独立连接."""
    import uvicorn

    uvicorn.run("my_agent.apps.api:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    app()
