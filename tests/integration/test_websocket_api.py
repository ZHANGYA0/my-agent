from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect

from my_agent.application.service import AgentService
from my_agent.apps import api
from my_agent.composition.bootstrap import ApplicationComponents
from my_agent.composition.settings import Settings
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.models import ModelRequest, ModelResponse, ModelStreamEvent
from my_agent.models.protocol import ModelProvider
from my_agent.observability.opentelemetry import OpenTelemetryObservability
from my_agent.observability.protocol import NoopObservability, Observability
from my_agent.observability.semantics import OPERATION, WEBSOCKET_COMMAND_SPAN
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


def _receive_operation(websocket: Any, request_id: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    while True:
        frame: dict[str, Any] = websocket.receive_json()
        if frame.get("request_id") == request_id:
            frames.append(frame)
            if frame["type"] in {"operation.completed", "error"}:
                return frames


def test_websocket_streams_follow_up_with_new_model_without_rewriting_history(
    tmp_path: Path,
) -> None:
    application = api.create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'ws-model.db').as_posix()}",
            workspace=tmp_path,
            model="first-model",
        )
    )
    with TestClient(application) as client, client.websocket_connect("/v1/ws") as ws:
        ws.send_json({"request_id": "start-1", "action": "start", "input": "first"})
        first_frames = _receive_operation(ws, "start-1")
        first_events = [frame["event"] for frame in first_frames if frame["type"] == "event"]
        first_started = first_events[0]
        conversation_id = first_started["conversation_id"]
        first_run_id = first_started["run_id"]

        ws.send_json(
            {
                "request_id": "follow-1",
                "action": "follow_up",
                "conversation_id": conversation_id,
                "input": "second",
                "model": "second-model",
            }
        )
        follow_frames = _receive_operation(ws, "follow-1")
        follow_events = [frame["event"] for frame in follow_frames if frame["type"] == "event"]

    assert first_started["payload"]["model"] == "first-model"
    assert follow_events[0]["payload"]["model"] == "second-model"
    assert follow_events[0]["parent_run_id"] == first_run_id
    assert all(frame["type"] != "error" for frame in [*first_frames, *follow_frames])

    async def verify_history() -> None:
        events = await application.state.container.event_store.load(first_run_id)
        assert events[0].payload["model"] == "first-model"

    asyncio.run(verify_history())


class _SlowSteeringProvider:
    name = "slow-steering"

    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="unused")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        self.calls += 1
        output = "DRAFT" if self.calls == 1 else "REVISED"
        yield ModelStreamEvent.text_delta(output)
        if self.calls == 1:
            await asyncio.sleep(0.2)
        yield ModelStreamEvent.completed(ModelResponse(final_text=output))


def _container(
    tmp_path: Path,
    provider: ModelProvider,
    observability: Observability | None = None,
) -> ApplicationComponents:
    settings = Settings(provider="demo", workspace=tmp_path, compaction_enabled=False)
    store = InMemoryEventStore()
    registry = ToolRegistry()
    resolved_observability = observability or NoopObservability()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
        observability=resolved_observability,
    )
    return ApplicationComponents(
        settings=settings,
        service=AgentService(runtime, store),
        runtime=runtime,
        event_store=store,
        observability=resolved_observability,
    )


def test_websocket_accepts_steering_while_events_are_streaming(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _SlowSteeringProvider()
    exporter = InMemorySpanExporter()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    observability = OpenTelemetryObservability(tracer_provider.get_tracer("websocket-test"))
    container = _container(tmp_path, provider, observability)

    async def fake_build_container(settings: Settings | None = None) -> ApplicationComponents:
        del settings
        return container

    monkeypatch.setattr(api, "build_container", fake_build_container)
    application = api.create_app(Settings(provider="demo", workspace=tmp_path))
    with TestClient(application) as client, client.websocket_connect("/v1/ws") as ws:
        ws.send_json({"request_id": "start-live", "action": "start", "input": "private"})
        start_frames: list[dict[str, Any]] = []
        run_id: str | None = None
        while True:
            frame: dict[str, Any] = ws.receive_json()
            start_frames.append(frame)
            if frame["type"] == "event":
                run_id = run_id or frame["event"]["run_id"]
                if frame["event"]["type"] == "message.delta":
                    break
        assert run_id is not None
        ws.send_json(
            {
                "request_id": "steer-live",
                "action": "steer",
                "run_id": run_id,
                "input": "PRIVATE-CORRECTION",
            }
        )

        completed: set[str] = set()
        while completed != {"start-live", "steer-live"}:
            frame = ws.receive_json()
            if frame["request_id"] == "start-live":
                start_frames.append(frame)
            if frame["type"] == "operation.completed":
                completed.add(frame["request_id"])

    event_types = [frame["event"]["type"] for frame in start_frames if frame["type"] == "event"]
    completed_outputs = [
        frame["event"]["payload"].get("output")
        for frame in start_frames
        if frame["type"] == "event" and frame["event"]["type"] == "run.completed"
    ]
    assert provider.calls == 2
    assert "steering.applied" in event_types
    assert completed_outputs == ["REVISED"]
    tracer_provider.force_flush()
    websocket_spans = [
        span for span in exporter.get_finished_spans() if span.name == WEBSOCKET_COMMAND_SPAN
    ]
    assert {
        span.attributes[OPERATION] for span in websocket_spans if span.attributes is not None
    } == {"websocket.start", "websocket.steer"}
    assert "PRIVATE-CORRECTION" not in repr(
        [dict(span.attributes or {}) for span in websocket_spans]
    )
    tracer_provider.shutdown()


def test_websocket_invalid_command_does_not_echo_private_fields(tmp_path: Path) -> None:
    application = api.create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'ws-invalid.db').as_posix()}",
            workspace=tmp_path,
        )
    )
    with TestClient(application) as client, client.websocket_connect("/v1/ws") as ws:
        ws.send_json(
            {
                "request_id": "invalid-1",
                "action": "not-supported",
                "input": "PRIVATE-CONTENT",
            }
        )
        frame = ws.receive_json()

    assert frame["type"] == "error"
    assert frame["request_id"] == "invalid-1"
    assert frame["error"]["code"] == "invalid_command"
    assert frame["error"]["message"] == "Command shape or field type is invalid."
    assert frame["error"]["retryable"] is False
    UUID(frame["error"]["correlation_id"])
    assert "PRIVATE-CONTENT" not in repr(frame)


def test_websocket_authentication_is_checked_before_accept(tmp_path: Path) -> None:
    application = api.create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'ws-auth.db').as_posix()}",
            workspace=tmp_path,
            api_bearer_token=SecretStr("test-ws-token"),
        )
    )
    with TestClient(application) as client:
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect("/v1/ws"):
                pass
        assert rejected.value.code == 4401

        with client.websocket_connect(
            "/v1/ws", headers={"Authorization": "Bearer test-ws-token"}
        ) as websocket:
            websocket.send_json({"request_id": "auth-1", "action": "start", "input": "ok"})
            frames = _receive_operation(websocket, "auth-1")
        assert frames[-1]["type"] == "operation.completed"


class _DisconnectProvider:
    name = "disconnect"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="unused")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        del request
        yield ModelStreamEvent.text_delta("PARTIAL")
        await asyncio.Event().wait()


def test_websocket_disconnect_does_not_falsely_cancel_the_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _DisconnectProvider()
    container = _container(tmp_path, provider)

    async def fake_build_container(settings: Settings | None = None) -> ApplicationComponents:
        del settings
        return container

    monkeypatch.setattr(api, "build_container", fake_build_container)
    application = api.create_app(Settings(provider="demo", workspace=tmp_path))
    run_id: UUID | None = None
    with TestClient(application) as client:
        with client.websocket_connect("/v1/ws") as ws:
            ws.send_json({"request_id": "disconnect-1", "action": "start", "input": "private"})
            while True:
                frame: dict[str, Any] = ws.receive_json()
                if frame["type"] == "event":
                    run_id = UUID(frame["event"]["run_id"])
                    if frame["event"]["type"] == "message.delta":
                        break
    assert run_id is not None

    events = asyncio.run(container.event_store.load(run_id))
    assert any(event.type.value == "model.started" for event in events)
    assert all(event.type.value != "run.cancelled" for event in events)
    if events[-1].type.value == "run.failed":
        assert any(event.type.value == "model.failed" for event in events)
