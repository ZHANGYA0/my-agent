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
