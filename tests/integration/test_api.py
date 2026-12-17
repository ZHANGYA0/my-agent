from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from my_agent.apps.api import create_app
from my_agent.composition.settings import Settings
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelPricing, ModelProviderCapabilities, ModelRoute


@pytest.mark.asyncio
async def test_api_starts_offline_demo_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    batches: list[bytes] = []

    def receive(
        client: httpx.Client, url: str, *, content: bytes, **kwargs: object
    ) -> httpx.Response:
        assert str(client.base_url.join(url)) == "http://127.0.0.1:16006/v1/traces"
        batches.append(content)
        return httpx.Response(200, request=httpx.Request("POST", client.base_url))

    monkeypatch.setattr(httpx.Client, "post", receive)
    database = (tmp_path / "api.db").as_posix()
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{database}",
            phoenix_enabled=True,
            phoenix_port=16006,
            workspace=tmp_path,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/v1/runs",
                json={"input": "/echo hello"},
                headers={"traceparent": "00-11111111111111111111111111111111-2222222222222222-01"},
            )
            conversation_id = response.json()["state"]["conversation_id"]
            observability = await client.get(
                "/v1/observability", params={"conversation_id": conversation_id}
            )
            recent = await client.get("/v1/conversations/recent")

    assert response.status_code == 200
    body = response.json()
    assert body["state"]["status"] == "completed"
    assert body["state"]["output"] == "工具返回: hello"
    assert any(
        event["type"] == EventType.CONTEXT_WINDOW_SELECTED.value
        and event["payload"]["strategy"] == "budgeted_context_v2"
        for event in body["events"]
    )
    assert observability.status_code == 404
    spans = [
        span
        for batch in batches
        for resource in ExportTraceServiceRequest.FromString(batch).resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
        if span.trace_id.hex() == "11" * 16
    ]
    attrs = {span.name: {a.key: a.value.string_value for a in span.attributes} for span in spans}
    assert attrs["agent.run"]["session.id"] == conversation_id
    assert attrs["agent.run"]["openinference.span.kind"] == "AGENT"
    assert attrs["agent.model.generate"]["openinference.span.kind"] == "LLM"
    assert attrs["agent.tool.execute"]["tool.name"] == "echo"
    assert "agent.turn" in attrs
    assert "agent.storage.operation" not in attrs
    assert b"hello" not in b"".join(batches)
    assert recent.status_code == 200
    assert recent.json()[0]["conversation_id"] == conversation_id
    assert recent.json()[0]["preview"]


@pytest.mark.asyncio
async def test_api_lists_tool_contracts_sent_to_the_model(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'tools.db').as_posix()}",
            workspace=tmp_path,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/v1/tools")

    assert response.status_code == 200
    names = {item["name"] for item in response.json()}
    assert "echo" in names
    echo = next(item for item in response.json() if item["name"] == "echo")
    assert echo["description"]
    assert echo["input_schema"]["type"] == "object"


@pytest.mark.asyncio
async def test_api_exposes_implemented_model_capabilities(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'capabilities.db').as_posix()}",
            workspace=tmp_path,
            model="demo-model",
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/v1/capabilities")

    assert response.status_code == 200
    assert response.json() == {
        "provider": "demo",
        "default_model": "demo-model",
        "workspace": str(tmp_path),
        "capabilities": {
            "streaming": True,
            "tool_calling": True,
            "reasoning_effort": False,
            "prompt_caching": False,
        },
    }


@pytest.mark.asyncio
async def test_api_accepts_per_run_token_budget(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'budget-api.db').as_posix()}",
            workspace=tmp_path,
            max_turns=3,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/v1/runs",
                json={
                    "input": "larger than one estimated token",
                    "budget": {
                        "max_total_tokens": 1,
                        "max_output_tokens_per_call": 1,
                    },
                },
            )

    assert response.status_code == 200
    body = response.json()
    assert body["state"]["status"] == "failed"
    assert body["state"]["budget"]["max_turns"] == 3
    assert body["state"]["budget"]["max_total_tokens"] == 1
    assert [event["type"] for event in body["events"]] == [
        "run.started",
        "run.budget_exhausted",
    ]


@pytest.mark.asyncio
async def test_api_accepts_200_turn_budget_and_rejects_over_limit(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'extended-budget-api.db').as_posix()}",
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/v1/runs",
                json={
                    "input": "/echo budget",
                    "budget": {
                        "max_turns": 200,
                        "max_wall_time_seconds": 1800,
                    },
                },
            )
            invalid = await client.post(
                "/v1/runs",
                json={
                    "input": "/echo rejected",
                    "budget": {"max_turns": 201},
                },
            )

    assert response.status_code == 200
    assert response.json()["state"]["status"] == "completed"
    assert response.json()["state"]["budget"]["max_turns"] == 200
    assert response.json()["state"]["budget"]["max_wall_time_seconds"] == 1800
    assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_api_merges_new_budget_dimensions_and_rejects_reasoning_preflight(
    tmp_path: Path,
) -> None:
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'budget-v2-api.db').as_posix()}",
            workspace=tmp_path,
            max_wall_time_seconds=30,
            max_repeated_tool_calls=4,
            max_output_tokens_per_call=32,
            pricing_version="api-test-v1",
            input_usd_per_million_tokens=Decimal(1),
            output_usd_per_million_tokens=Decimal(2),
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/v1/runs",
                json={
                    "input": "reason",
                    "budget": {"reasoning_effort": "high", "max_cost_usd": "0.01"},
                },
            )

    assert response.status_code == 200
    body = response.json()
    assert body["state"]["budget"]["max_wall_time_seconds"] == 30
    assert body["state"]["budget"]["max_repeated_tool_calls"] == 4
    assert body["state"]["budget"]["pricing"]["version"] == "api-test-v1"
    assert body["events"][-1]["payload"]["dimension"] == "reasoning_capability"
    assert all(event["type"] != "model.started" for event in body["events"])


@pytest.mark.asyncio
async def test_api_routes_with_explicit_versioned_catalog(tmp_path: Path) -> None:
    capabilities = ModelProviderCapabilities(streaming=True, tool_calling=True)
    routes = [
        ModelRoute(
            route_id="costly",
            catalog_version="api-catalog-v1",
            provider="demo",
            model="demo-costly",
            capabilities=capabilities,
            pricing=ModelPricing(
                version="api-price-v1",
                input_usd_per_million_tokens=Decimal(10),
                output_usd_per_million_tokens=Decimal(10),
            ),
        ),
        ModelRoute(
            route_id="cheap",
            catalog_version="api-catalog-v1",
            provider="demo",
            model="demo-cheap",
            capabilities=capabilities,
            pricing=ModelPricing(
                version="api-price-v1",
                input_usd_per_million_tokens=Decimal(1),
                output_usd_per_million_tokens=Decimal(1),
            ),
        ),
    ]
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'routing-api.db').as_posix()}",
            workspace=tmp_path,
            max_output_tokens_per_call=32,
            # This tests routing, not whether the built-in tool catalog fits
            # the fallback 16K window for an unknown synthetic model.
            model_context_window_tokens=32_768,
            model_routes=routes,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            capability_response = await client.get("/v1/capabilities")
            response = await client.post("/v1/runs", json={"input": "route this"})

    assert response.status_code == 200
    body = response.json()
    selected_events = [event for event in body["events"] if event["type"] == "model.route_selected"]
    assert selected_events, [
        (
            event["type"],
            event["payload"].get("category"),
            event["payload"].get("dimension"),
            event["payload"].get("model"),
        )
        for event in body["events"]
    ]
    selected = selected_events[0]
    assert selected["payload"]["route_id"] == "cheap"
    assert selected["payload"]["catalog_version"] == "api-catalog-v1"
    assert body["state"]["model_route_id"] == "cheap"
    assert body["state"]["model_route_model"] == "demo-cheap"
    assert capability_response.json()["provider"] == "router"
    assert capability_response.json()["default_model"] == "auto"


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
            conversation_response = await client.get(f"/v1/conversations/{conversation_id}")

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


@pytest.mark.asyncio
async def test_follow_up_sse_streams_a_new_linked_run(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'follow-up-sse.db').as_posix()}",
            workspace=tmp_path,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await client.post("/v1/runs", json={"input": "first"})
            conversation_id = first.json()["state"]["conversation_id"]
            response = await client.post(
                f"/v1/conversations/{conversation_id}/messages/sse",
                json={"input": "second"},
            )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: run.started\n" in response.text
    assert "event: message.delta\n" in response.text
    assert "event: run.completed\n" in response.text
    assert f'"conversation_id":"{conversation_id}"' in response.text


@pytest.mark.asyncio
async def test_steer_endpoint_persists_sensitive_request_for_running_run(
    tmp_path: Path,
) -> None:
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'steer.db').as_posix()}",
            workspace=tmp_path,
        )
    )
    run_id = uuid4()
    async with app.router.lifespan_context(app):
        await app.state.container.event_store.append(
            run_id,
            EventType.RUN_STARTED,
            {"input": "start", "model": "demo", "instructions": "safe"},
            expected_sequence=0,
            conversation_id=run_id,
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                f"/v1/runs/{run_id}/steer",
                json={"input": "private correction"},
            )

    assert response.status_code == 200
    event = response.json()
    assert event["type"] == "steering.requested"
    assert event["sensitivity"] == "sensitive"
    assert event["payload"] == {"input": "private correction"}


@pytest.mark.asyncio
async def test_retry_and_undo_endpoints_keep_history_append_only(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'retry-undo.db').as_posix()}",
            workspace=tmp_path,
        )
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first_response = await client.post("/v1/runs", json={"input": "keep me"})
            first = first_response.json()
            source_run_id = first["state"]["run_id"]
            conversation_id = first["state"]["conversation_id"]
            source_before = await app.state.container.event_store.load(first["state"]["run_id"])

            retry_response = await client.post(f"/v1/runs/{source_run_id}/retry")
            retry = retry_response.json()
            undo_response = await client.post(f"/v1/conversations/{conversation_id}/undo")
            conversation_response = await client.get(f"/v1/conversations/{conversation_id}")
            source_after = await app.state.container.event_store.load(first["state"]["run_id"])

    assert first_response.status_code == 200
    assert retry_response.status_code == 200
    assert retry["state"]["operation"] == "retry"
    assert retry["state"]["retry_of_run_id"] == source_run_id
    assert retry["state"]["parent_run_id"] == source_run_id
    assert any(event["type"] == "run.retry_started" for event in retry["events"])
    assert undo_response.status_code == 200
    conversation = conversation_response.json()["conversation"]
    assert conversation["undone_run_ids"] == [retry["state"]["run_id"]]
    assert [message["content"] for message in conversation["messages"]] == [
        "keep me",
        "演示模式收到: keep me",
    ]
    assert source_after == source_before


@pytest.mark.asyncio
async def test_observability_lists_conversations_from_every_workspace(tmp_path: Path) -> None:
    database = tmp_path / "shared.db"
    url = f"sqlite+aiosqlite:///{database.as_posix()}"
    workspace_a = tmp_path / "alpha"
    workspace_b = tmp_path / "beta"
    workspace_a.mkdir()
    workspace_b.mkdir()
    marker = "workspace-alpha-only-marker"
    app_a = create_app(
        Settings(provider="demo", database_url=url, workspace=workspace_a, compaction_enabled=False)
    )
    async with app_a.router.lifespan_context(app_a):
        transport = httpx.ASGITransport(app=app_a)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            started = await client.post("/v1/runs", json={"input": marker})
            conversation_id = started.json()["state"]["conversation_id"]
            visible = await client.get("/v1/conversations/recent")
            found = await client.get("/v1/conversations", params={"query": marker})

    assert started.status_code == 200
    assert visible.json()[0]["conversation_id"] == conversation_id
    assert found.json()[0]["conversation_id"] == conversation_id

    app_b = create_app(
        Settings(provider="demo", database_url=url, workspace=workspace_b, compaction_enabled=False)
    )
    async with app_b.router.lifespan_context(app_b):
        transport = httpx.ASGITransport(app=app_b)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            listed = await client.get("/v1/conversations/recent")
            found = await client.get("/v1/conversations", params={"query": marker})
            opened = await client.get(f"/v1/conversations/{conversation_id}")
            capabilities = await client.get("/v1/capabilities")

    assert listed.status_code == 200
    assert listed.json()[0]["conversation_id"] == conversation_id
    assert listed.json()[0]["workspace_root"] == str(workspace_a.resolve())
    assert found.json()[0]["conversation_id"] == conversation_id
    assert opened.status_code == 200
    assert capabilities.json()["workspace"] == str(workspace_b)
