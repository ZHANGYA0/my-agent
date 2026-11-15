from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from my_agent.apps.api import API_VERSION_HEADER, create_app
from my_agent.composition.settings import Settings
from my_agent.domain.events import CURRENT_EVENT_SCHEMA_VERSION, EventType, SensitivityLevel
from my_agent.tools.results import LocalToolResultStore


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        provider="demo",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'product-api.db').as_posix()}",
        workspace=tmp_path,
        api_bearer_token=SecretStr("test-client-token"),
    )


@pytest.mark.asyncio
async def test_versioned_api_requires_auth_and_uses_one_safe_error_envelope(
    tmp_path: Path,
) -> None:
    application = create_app(_settings(tmp_path))
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/health")
            unauthorized = await client.get("/v1/protocol")
            headers = {"Authorization": "Bearer test-client-token"}
            protocol = await client.get("/v1/protocol", headers=headers)
            unsupported = await client.get(
                "/v1/protocol",
                headers={**headers, API_VERSION_HEADER: "99"},
            )
            invalid = await client.post(
                "/v1/runs",
                headers=headers,
                json={"input": {"private": "must-not-be-echoed"}},
            )

    assert health.status_code == 200
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "authentication_required"
    assert protocol.status_code == 200
    assert protocol.headers[API_VERSION_HEADER] == "1"
    assert protocol.json()["event_schema_version"] == CURRENT_EVENT_SCHEMA_VERSION
    assert protocol.json()["transports"] == ["http", "sse", "websocket"]
    assert unsupported.status_code == 426
    assert unsupported.json()["error"]["code"] == "unsupported_api_version"
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "invalid_request"
    assert "must-not-be-echoed" not in invalid.text


@pytest.mark.asyncio
async def test_authenticated_search_timeline_and_artifact_delivery_share_event_source(
    tmp_path: Path,
) -> None:
    application = create_app(_settings(tmp_path))
    run_id = uuid4()
    conversation_id = uuid4()
    async with application.router.lifespan_context(application):
        container = application.state.container
        await container.event_store.append(
            run_id,
            EventType.RUN_STARTED,
            {"input": "findable phase one message", "model": "demo", "instructions": "safe"},
            expected_sequence=0,
            conversation_id=conversation_id,
        )
        await container.event_store.append(
            run_id,
            EventType.STEERING_REQUESTED,
            {"input": "restricted correction"},
            expected_sequence=1,
            conversation_id=conversation_id,
            sensitivity=SensitivityLevel.RESTRICTED,
        )
        blobs = LocalToolResultStore(tmp_path / ".my-agent" / "artifacts")
        stored = await blobs.save_text(
            run_id,
            "product-api",
            "artifact through authenticated API",
            filename="report.txt",
        )
        await container.event_store.append(
            run_id,
            EventType.ARTIFACT_CREATED,
            {
                "sha256": stored.sha256,
                "total_bytes": stored.total_bytes,
                "media_type": stored.media_type,
                "filename": stored.filename,
                "source_kind": stored.source_kind,
                "source_call_id": "product-api",
            },
            expected_sequence=2,
            conversation_id=conversation_id,
            artifact_id=stored.artifact_id,
            sensitivity=SensitivityLevel.SENSITIVE,
        )

        transport = httpx.ASGITransport(app=application)
        headers = {"Authorization": "Bearer test-client-token"}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            search = await client.get(
                "/v1/conversations",
                params={"query": "PHASE ONE"},
                headers=headers,
            )
            timeline = await client.get(
                f"/v1/conversations/{conversation_id}/timeline",
                headers=headers,
            )
            full_timeline = await client.get(
                f"/v1/conversations/{conversation_id}/timeline",
                params={"include_restricted": True},
                headers=headers,
            )
            listed = await client.get(
                f"/v1/conversations/{conversation_id}/artifacts",
                headers=headers,
            )
            preview = await client.get(
                f"/v1/conversations/{conversation_id}/artifacts/{stored.artifact_id}/preview",
                headers=headers,
            )
            content = await client.get(
                f"/v1/conversations/{conversation_id}/artifacts/{stored.artifact_id}/content",
                headers=headers,
            )

    assert search.status_code == 200
    assert search.json()[0]["conversation_id"] == str(conversation_id)
    assert "phase one" in search.json()[0]["snippet"]
    assert [event["type"] for event in timeline.json()] == [
        "run.started",
        "artifact.created",
    ]
    assert [event["type"] for event in full_timeline.json()] == [
        "run.started",
        "steering.requested",
        "artifact.created",
    ]
    assert listed.json()[0]["artifact_id"] == stored.artifact_id
    assert preview.json()["content"] == "artifact through authenticated API"
    assert content.content == b"artifact through authenticated API"
    assert content.headers["x-content-sha256"] == stored.sha256


@pytest.mark.asyncio
async def test_built_workbench_is_served_without_bypassing_api_auth(tmp_path: Path) -> None:
    application = create_app(_settings(tmp_path))
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            page = await client.get("/")
            asset_path = next(
                part.removeprefix('src="')
                for part in page.text.split()
                if part.startswith('src="/assets/')
            ).removesuffix('"></script>')
            asset = await client.get(asset_path)
            protected = await client.get("/v1/protocol")

    assert page.status_code == 200
    assert "My Agent 可观测工作台" in page.text
    assert asset.status_code == 200
    assert "javascript" in asset.headers["content-type"]
    assert protected.status_code == 401
