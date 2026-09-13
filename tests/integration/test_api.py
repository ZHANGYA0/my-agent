from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from my_agent.apps.api import create_app
from my_agent.composition.settings import Settings


@pytest.mark.asyncio
async def test_api_starts_offline_demo_run(tmp_path: Path) -> None:
    database = (tmp_path / "api.db").as_posix()
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{database}",
            workspace=tmp_path,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/v1/runs", json={"input": "/echo hello"})

    assert response.status_code == 200
    body = response.json()
    assert body["state"]["status"] == "completed"
    assert body["state"]["output"] == "工具返回: hello"


@pytest.mark.asyncio
async def test_api_appends_follow_up_and_rebuilds_conversation(tmp_path: Path) -> None:
    database = (tmp_path / "conversation-api.db").as_posix()
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{database}",
            workspace=tmp_path,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first_response = await client.post("/v1/runs", json={"input": "first"})
            first = first_response.json()
            conversation_id = first["state"]["conversation_id"]
            follow_up_response = await client.post(
                f"/v1/conversations/{conversation_id}/messages",
                json={"input": "second"},
            )
            conversation_response = await client.get(
                f"/v1/conversations/{conversation_id}"
            )

    assert first_response.status_code == 200
    assert follow_up_response.status_code == 200
    follow_up = follow_up_response.json()
    assert follow_up["state"]["run_id"] != first["state"]["run_id"]
    assert follow_up["state"]["parent_run_id"] == first["state"]["run_id"]
    assert conversation_response.status_code == 200
    conversation = conversation_response.json()["conversation"]
    assert [message["content"] for message in conversation["messages"]] == [
        "first",
        "演示模式收到: first",
        "second",
        "演示模式收到: second",
    ]


@pytest.mark.asyncio
async def test_sse_endpoint_emits_typed_model_deltas(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'sse.db').as_posix()}",
            workspace=tmp_path,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/v1/runs/sse", json={"input": "stream me"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: message.delta\n" in response.text
    assert "event: run.completed\n" in response.text
    assert "data: {" in response.text


@pytest.mark.asyncio
async def test_cancel_endpoint_rejects_completed_run(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'cancel.db').as_posix()}",
            workspace=tmp_path,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            started = await client.post("/v1/runs", json={"input": "already done"})
            run_id = started.json()["state"]["run_id"]
            cancelled = await client.post(f"/v1/runs/{run_id}/cancel")

    assert cancelled.status_code == 409
