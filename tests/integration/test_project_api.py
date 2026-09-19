from __future__ import annotations

from pathlib import Path

from httpx import ASGITransport, AsyncClient

from my_agent.apps.api import create_app
from my_agent.composition.settings import Settings


async def test_web_project_attachment_and_conversation_flow(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'projects.db').as_posix()}",
        )
    )
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created_response = await client.post(
                "/v1/projects",
                json={"name": "Data project", "instructions": "Use exact source values."},
            )
            assert created_response.status_code == 201
            project = created_response.json()
            project_id = project["project_id"]

            upload_response = await client.post(
                f"/v1/projects/{project_id}/attachments",
                files={"file": ("sales.csv", b"region,units\nnorth,7\n", "text/csv")},
            )
            assert upload_response.status_code == 201
            attachment = upload_response.json()
            assert attachment["filename"] == "sales.csv"

            run_response = await client.post(
                f"/v1/projects/{project_id}/runs",
                json={"input": "Acknowledge the attached sales file."},
            )
            assert run_response.status_code == 200
            run = run_response.json()
            conversation_id = run["state"]["conversation_id"]
            started = run["events"][0]
            assert started["payload"]["workspace_path"] == project["workspace_path"]
            assert "Project attachments" in started["payload"]["instructions"]
            assert "attachments/sales.csv" in started["payload"]["instructions"]

            follow_up = await client.post(
                f"/v1/conversations/{conversation_id}/messages",
                json={"input": "Continue in the same project."},
            )
            assert follow_up.status_code == 200
            assert follow_up.json()["state"]["workspace_path"] == project["workspace_path"]

            refreshed = (await client.get(f"/v1/projects/{project_id}")).json()
            assert refreshed["conversation_ids"] == [conversation_id]
            assert len(refreshed["attachments"]) == 1

            content_response = await client.get(
                f"/v1/projects/{project_id}/attachments/{attachment['attachment_id']}/content"
            )
            assert content_response.content == b"region,units\nnorth,7\n"
            assert content_response.headers["x-content-sha256"] == attachment["sha256"]

            removed = await client.delete(
                f"/v1/projects/{project_id}/attachments/{attachment['attachment_id']}"
            )
            assert removed.status_code == 200
            assert removed.json()["attachments"] == []
            assert (
                await client.get(
                    f"/v1/projects/{project_id}/attachments/{attachment['attachment_id']}/content"
                )
            ).status_code == 404


async def test_project_upload_limits_and_cross_project_isolation(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            workspace=tmp_path,
            project_attachment_max_bytes=4,
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'limits.db').as_posix()}",
        )
    )
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = (await client.post("/v1/projects", json={"name": "First"})).json()
            second = (await client.post("/v1/projects", json={"name": "Second"})).json()
            too_large = await client.post(
                f"/v1/projects/{first['project_id']}/attachments",
                files={"file": ("large.txt", b"12345", "text/plain")},
            )
            assert too_large.status_code == 422
            uploaded = (
                await client.post(
                    f"/v1/projects/{first['project_id']}/attachments",
                    files={"file": ("small.txt", b"1234", "text/plain")},
                )
            ).json()
            assert (
                await client.get(
                    f"/v1/projects/{second['project_id']}/attachments/"
                    f"{uploaded['attachment_id']}/content"
                )
            ).status_code == 404
            assert (await client.get(f"/v1/projects/{second['project_id']}")).json()[
                "attachments"
            ] == []
