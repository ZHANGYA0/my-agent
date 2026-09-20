from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

import pytest
from typer.testing import CliRunner

from my_agent.application.service import ConversationView, RunView
from my_agent.apps import cli
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import (
    ConversationProjection,
    ModelProviderCapabilities,
    RunState,
    RunStatus,
)


class _SteeringService:
    def __init__(
        self,
        event: AgentEvent,
        *,
        retry_view: RunView | None = None,
        undo_view: ConversationView | None = None,
    ) -> None:
        self.event = event
        self.retry_view = retry_view
        self.undo_view = undo_view
        self.calls: list[tuple[UUID, str]] = []
        self.retry_calls: list[UUID] = []
        self.undo_calls: list[UUID] = []

    async def steer(self, run_id: UUID, prompt: str) -> AgentEvent:
        self.calls.append((run_id, prompt))
        return self.event

    async def retry(self, run_id: UUID) -> RunView:
        self.retry_calls.append(run_id)
        assert self.retry_view is not None
        return self.retry_view

    async def undo(self, conversation_id: UUID) -> ConversationView:
        self.undo_calls.append(conversation_id)
        assert self.undo_view is not None
        return self.undo_view


class _Container:
    def __init__(self, service: _SteeringService) -> None:
        self.service = service
        self.closed = False

    async def close(self) -> None:
        self.closed = True


def test_cli_steer_queues_request_without_printing_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = uuid4()
    event = AgentEvent(
        run_id=run_id,
        sequence=1,
        type=EventType.STEERING_REQUESTED,
        payload={"input": "PRIVATE-CORRECTION"},
    )
    service = _SteeringService(event)
    container = _Container(service)

    async def fake_build_container() -> _Container:
        return container

    monkeypatch.setattr(cli, "build_container", fake_build_container)
    result = CliRunner().invoke(
        cli.app,
        ["steer", str(run_id), "PRIVATE-CORRECTION"],
    )

    assert result.exit_code == 0
    assert service.calls == [(run_id, "PRIVATE-CORRECTION")]
    assert str(event.id) in result.stdout
    assert "PRIVATE-CORRECTION" not in result.stdout
    assert container.closed is True


def test_cli_retry_reports_linked_run(monkeypatch: pytest.MonkeyPatch) -> None:
    source_run_id = uuid4()
    retry_run_id = uuid4()
    state = RunState(
        run_id=retry_run_id,
        conversation_id=source_run_id,
        parent_run_id=source_run_id,
        operation="retry",
        retry_of_run_id=source_run_id,
        status=RunStatus.COMPLETED,
        output="fresh",
    )
    service = _SteeringService(
        AgentEvent(run_id=source_run_id, sequence=1, type=EventType.RUN_STARTED),
        retry_view=RunView(state=state, events=[]),
    )
    container = _Container(service)

    async def fake_build_container() -> _Container:
        return container

    monkeypatch.setattr(cli, "build_container", fake_build_container)
    result = CliRunner().invoke(cli.app, ["retry", str(source_run_id)])

    assert result.exit_code == 0
    assert service.retry_calls == [source_run_id]
    assert str(retry_run_id) in result.stdout
    assert str(source_run_id) in result.stdout
    assert "fresh" in result.stdout
    assert container.closed is True


def test_cli_undo_reports_target_without_message_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id = uuid4()
    undone_run_id = uuid4()
    service = _SteeringService(
        AgentEvent(run_id=conversation_id, sequence=1, type=EventType.RUN_STARTED),
        undo_view=ConversationView(
            conversation=ConversationProjection(
                conversation_id=conversation_id,
                undone_run_ids=[undone_run_id],
            ),
            events=[],
        ),
    )
    container = _Container(service)

    async def fake_build_container() -> _Container:
        return container

    monkeypatch.setattr(cli, "build_container", fake_build_container)
    result = CliRunner().invoke(cli.app, ["undo", str(conversation_id)])

    assert result.exit_code == 0
    assert service.undo_calls == [conversation_id]
    assert str(undone_run_id) in result.stdout
    assert "completed" in result.stdout
    assert container.closed is True


class _CapabilityRuntime:
    model_capabilities = ModelProviderCapabilities(streaming=True, tool_calling=True)


class _CapabilitySettings:
    provider = "demo"
    resolved_model = "demo-model"


class _CapabilityContainer:
    runtime = _CapabilityRuntime()
    settings = _CapabilitySettings()

    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


def test_cli_capabilities_reports_only_declared_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container = _CapabilityContainer()

    async def fake_build_container() -> _CapabilityContainer:
        return container

    monkeypatch.setattr(cli, "build_container", fake_build_container)
    result = CliRunner().invoke(cli.app, ["capabilities"])

    assert result.exit_code == 0
    assert "provider: demo" in result.stdout
    assert "default_model: demo-model" in result.stdout
    assert "streaming: true" in result.stdout
    assert "tool_calling: true" in result.stdout
    assert "reasoning_effort: false" in result.stdout
    assert container.closed is True


def test_cli_rejects_non_positive_token_budget_before_building_container() -> None:
    result = CliRunner().invoke(cli.app, ["run", "x", "--max-total-tokens", "0"])

    assert result.exit_code == 2
    assert "x>=1" in result.stderr


def test_cli_help_never_launches_tui(monkeypatch: pytest.MonkeyPatch) -> None:
    launched = False

    def fail_launch(workspace: Path, provider: str | None, model: str | None) -> None:
        nonlocal launched
        del workspace, provider, model
        launched = True

    monkeypatch.setattr(cli, "_launch_tui", fail_launch)
    result = CliRunner().invoke(cli.app, ["--help"])

    assert result.exit_code == 0
    assert "Commands" in result.stdout
    assert launched is False


def test_tui_workspace_option_rejects_missing_directory(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        cli.app,
        ["tui", "--workspace", str(tmp_path / "missing")],
    )

    assert result.exit_code == 2
    assert "does not exist" in result.stderr
