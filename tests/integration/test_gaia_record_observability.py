from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from my_agent.apps.api import create_app
from my_agent.composition.settings import Settings
from my_agent.domain.events import EventType, SensitivityLevel
from my_agent.observability.gaia_records import GaiaRecordArchive
from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore
from my_agent.tools.results import LocalToolResultStore


async def fixture_archive(root: Path) -> tuple[Path, str, str, str]:
    task = str(uuid4())
    case = root / "batch-a" / "cases" / task
    case.mkdir(parents=True)
    database = case / "events.db"
    store = SqlAlchemyEventStore(f"sqlite+aiosqlite:///{database.as_posix()}")
    await store.initialize()
    run = uuid4()
    await store.append(
        run,
        EventType.RUN_STARTED,
        {
            "input": "Which train arrived?",
            "model": "demo",
            "instructions": "test instructions",
            "workspace_path": str(case / "workspace"),
            "operation": "start",
        },
    )
    model_call = uuid4()
    started = await store.append(
        run,
        EventType.MODEL_STARTED,
        {
            "model": "demo",
            "provider": "demo",
            "item_count": 1,
            "request": {
                "instructions": "complete original prompt " + "x" * 30_000,
                "items": [{"kind": "message", "role": "user", "content": "Which train arrived?"}],
                "tools": [],
            },
        },
        model_call_id=model_call,
    )
    await store.append(
        run,
        EventType.MODEL_COMPLETED,
        {
            "final_text": "final answer",
            "usage": {"input_tokens": 12, "output_tokens": 2},
        },
        model_call_id=model_call,
    )
    await store.append(
        run,
        EventType.TOOL_COMPLETED,
        {
            "call": {
                "name": "web_fetch",
                "call_id": "fetch-1",
                "arguments": {"url": "https://example.com"},
            },
            "output": "full tool result " + "z" * 50_000,
        },
    )
    await store.append(
        run,
        EventType.TOOL_ACTION_PREVIEWED,
        {"secret_preview": "restricted proof"},
        sensitivity=SensitivityLevel.RESTRICTED,
    )
    blobs = LocalToolResultStore(case / "workspace" / ".my-agent" / "artifacts")
    artifact = await blobs.save_text(
        run, "fetch-1", "saved complete evidence", filename="evidence.txt"
    )
    await store.append(
        run,
        EventType.ARTIFACT_CREATED,
        artifact.model_dump(mode="json"),
        artifact_id=artifact.artifact_id,
    )
    await store.append(run, EventType.RUN_COMPLETED, {"output": "final answer"})
    await store.close()
    (root / "batch-a" / "manifest.json").write_text(
        json.dumps(
            {
                "benchmark": "GAIA validation local subset",
                "provider": "demo",
                "model": "demo",
                "selected_task_ids": [task],
                "api_key": "credential-field-must-not-be-returned",
            }
        ),
        encoding="utf-8",
    )
    (root / "batch-a" / "results.json").write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "task_id": task,
                        "run_id": str(run),
                        "level": 2,
                        "correct": False,
                        "status": "completed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return database, str(started.id), artifact.artifact_id, task


@pytest.mark.asyncio
async def test_gaia_archive_read_only_distinct_attempts_lazy_bodies_and_download(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    tmp_path = tmp_path_factory.mktemp("g")
    root = tmp_path
    database, event_id, artifact_id, task = await fixture_archive(root)
    shutil.copytree(root / "batch-a", root / "batch-b")
    original_hashes = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }
    settings = Settings(
        provider="demo",
        workspace=tmp_path / "normal",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'system.db'}",
        gaia_record_roots=[root],
        api_bearer_token=SecretStr("local-review-token"),
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/v1/gaia/attempts")).status_code == 401
            client.headers["Authorization"] = "Bearer local-review-token"
            page = (await client.get("/v1/gaia/attempts?limit=1&level=2&query=train")).json()
            assert page["total"] == 2 and page["has_more"] is True
            attempt = page["items"][0]
            assert attempt["original_score"] is False and attempt["task_id"] == task
            other_page = (await client.get("/v1/gaia/attempts?offset=1&limit=1")).json()
            assert other_page["items"][0]["attempt_id"] != attempt["attempt_id"]
            prefix = f"/v1/gaia/attempts/{attempt['attempt_id']}"
            response = await client.get(prefix)
            assert response.headers["cache-control"] == "no-store"
            detail = response.json()
            assert detail["deferred_count"] == 2 and len(detail["events"]) == 6
            assert "credential-field-must-not-be-returned" not in response.text
            assert "restricted proof" not in response.text
            assert (await client.get(prefix + "?include_restricted=true")).json()["events"][4][
                "payload"
            ]["secret_preview"] == "restricted proof"
            full = (await client.get(prefix + f"/events/{event_id}")).json()
            assert full["payload"]["request"]["instructions"].endswith("x" * 30_000)
            assert full["archive_payload_deferred"] is False
            download = await client.get(prefix + "/events")
            rows = [json.loads(line) for line in download.text.splitlines()]
            assert len(rows) == 6 and "z" * 50_000 in download.text
            assert "restricted proof" not in download.text
            assert (await client.get(prefix + "/sources")).status_code == 200
            artifacts = (await client.get(prefix + "/artifacts")).json()
            assert artifacts[0]["artifact_id"] == artifact_id
            preview = await client.get(prefix + f"/artifacts/{artifact_id}/preview")
            assert preview.status_code == 200, preview.text
            assert preview.json()["content"] == "saved complete evidence"
            assert (
                await client.get(prefix + f"/artifacts/{artifact_id}/content")
            ).content == b"saved complete evidence"
            assert (await client.get(prefix + f"/events/{uuid4()}")).status_code == 404
            assert (await client.post(prefix, json={})).status_code == 405
            assert (await client.get("/v1/conversations/recent")).json() == []
    for path, expected in original_hashes.items():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
    with sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True) as connection:
        assert connection.execute("SELECT COUNT(*) FROM agent_events").fetchone()[0] == 7


@pytest.mark.asyncio
async def test_gaia_filters_corruption_sensitivity_and_attempt_isolation(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    tmp_path = tmp_path_factory.mktemp("g")
    database, event_id, _, _ = await fixture_archive(tmp_path)
    archive = GaiaRecordArchive([tmp_path])
    assert archive.list(level=1)["total"] == 0
    assert archive.list(status="failed")["total"] == 0
    row = archive.list()["items"][0]
    assert archive.list(batch=row["batch_id"])["total"] == 1
    with pytest.raises(KeyError):
        archive.get("../outside/events.db")
    with pytest.raises(PermissionError):
        archive._checked(tmp_path.parent / "outside.db")  # pyright: ignore[reportPrivateUsage]
    with archive._connect(database) as connection:  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM agent_events")
    # A malformed separate case remains an explicit issue, not a silent successful empty result.
    corrupt = database.parent.parent / str(uuid4()) / "events.db"
    corrupt.parent.mkdir()
    corrupt.write_bytes(b"not a sqlite database")
    page = archive.list()
    assert page["total"] == 1 and page["issues"][0]["error_type"] == "DatabaseError"
    events = archive.events(row["attempt_id"], preview=False, event_id=UUID(event_id))
    assert len(events) == 1
    results_path = database.parent.parent.parent / "results.json"
    results_before = results_path.read_bytes()
    results_path.write_text('{"cases": null}', encoding="utf-8")
    invalid_results = archive.list()
    assert invalid_results["total"] == 0
    assert invalid_results["issues"][0]["error_type"] == "ValueError"
    results_path.write_bytes(results_before)
    # Removed/moved archives must disappear when the index is refreshed.
    database.rename(database.with_suffix(".moved"))
    assert archive.list()["total"] == 0
