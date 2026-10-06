from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from my_agent.apps.api import create_app
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.events import EventType


@pytest.mark.asyncio
async def test_new_run_reloads_instruction_files_but_old_run_keeps_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global_root = tmp_path / "global"
    global_root.mkdir()
    (global_root / "AGENTS.md").write_text("Global preference A.", encoding="utf-8")
    monkeypatch.setattr("my_agent.composition.bootstrap.system_home", lambda: global_root)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    project_file = workspace / "AGENTS.md"
    project_file.write_text("Project instruction A.", encoding="utf-8")
    database = (tmp_path / "events.db").as_posix()
    container = await build_container(
        Settings(
            provider="demo", workspace=workspace,
            database_url=f"sqlite+aiosqlite:///{database}",
        )
    )
    try:
        first = await container.service.start(
            "first", model="demo", instructions="Run instruction A."
        )
        assert first.state.conversation_id is not None
        first_started = next(event for event in first.events if event.type == EventType.RUN_STARTED)
        source_kinds = [
            item["kind"] for item in first_started.payload["instruction_snapshot"]["sources"]
        ]
        assert source_kinds == [
            "core", "global", "workspace", "run"
        ]
        assert "Global preference A." in first_started.payload["instructions"]
        assert "Project instruction A." in first_started.payload["instructions"]
        project_file.write_text("Project instruction B.", encoding="utf-8")
        second = await container.service.follow_up(
            first.state.conversation_id, "second", model="demo", instructions="Run instruction A."
        )
        second_started = next(
            event for event in second.events if event.type == EventType.RUN_STARTED
        )
        assert "Project instruction B." in second_started.payload["instructions"]
        assert "Project instruction B." not in first_started.payload["instructions"]
        assert (
            first_started.payload["instruction_snapshot"]["sha256"]
            != second_started.payload["instruction_snapshot"]["sha256"]
        )
        replayed = await container.event_store.load(first.state.run_id)
        assert replayed[0].payload["instructions"] == first_started.payload["instructions"]

        stream = container.runtime.start("third", model="demo", instructions="")
        third_started = await anext(stream)
        assert "Project instruction B." in third_started.payload["instructions"]
        project_file.write_text("Project instruction C.", encoding="utf-8")
        third_events = [event async for event in stream]
        model_started = next(
            event for event in third_events if event.type == EventType.MODEL_STARTED
        )
        assert "Project instruction B." in model_started.payload["request"]["instructions"]
        assert "Project instruction C." not in model_started.payload["request"]["instructions"]
        retry_events = [event async for event in container.runtime.retry(third_started.run_id)]
        retry_started = next(
            event for event in retry_events if event.type == EventType.RUN_STARTED
        )
        assert retry_started.payload["instructions"] == third_started.payload["instructions"]
        assert (
            retry_started.payload["instruction_snapshot"]
            == third_started.payload["instruction_snapshot"]
        )
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_api_uses_same_instruction_assembler_and_reports_invalid_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global_root = tmp_path / "global"
    global_root.mkdir()
    monkeypatch.setattr("my_agent.composition.bootstrap.system_home", lambda: global_root)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    project_file = workspace / "AGENTS.md"
    project_file.write_text("Use the project conventions.", encoding="utf-8")
    database = (tmp_path / "api.db").as_posix()
    app = create_app(
        Settings(
            provider="demo", workspace=workspace,
            database_url=f"sqlite+aiosqlite:///{database}",
        )
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/runs", json={"input": "/echo hello", "instructions": "Use Chinese."}
            )
            assert response.status_code == 200
            started = next(
                event for event in response.json()["events"]
                if event["type"] == EventType.RUN_STARTED.value
            )
            assert "Use the project conventions." in started["payload"]["instructions"]
            assert "Use Chinese." in started["payload"]["instructions"]
            project_file.write_bytes(b"x" * (64 * 1024 + 1))
            invalid = await client.post("/v1/runs", json={"input": "hello"})
            assert invalid.status_code == 422
            assert "64 KiB" in invalid.json()["error"]["message"]
            for path in ("/v1/runs/stream", "/v1/runs/sse"):
                streamed = await client.post(path, json={"input": "hello"})
                assert streamed.status_code == 422
                assert "64 KiB" in streamed.json()["error"]["message"]
            conversation_id = response.json()["state"]["conversation_id"]
            follow_up = await client.post(
                f"/v1/conversations/{conversation_id}/messages/sse",
                json={"input": "continue"},
            )
            assert follow_up.status_code == 422
            assert "64 KiB" in follow_up.json()["error"]["message"]
