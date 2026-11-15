from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from my_agent.apps.api import create_app
from my_agent.composition.settings import Settings
from my_agent.observability.api_capture import ApiCaptureStore, api_capture_scope
from my_agent.observability.http_capture import capture_async_client


@pytest.mark.asyncio
async def test_runtime_to_actual_sdk_to_persistent_workbench_and_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    credential = "only-for-auth-not-for-observability"

    def vendor(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "chat-id",
                "object": "chat.completion",
                "created": 1,
                "model": "local-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "observable answer"},
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 2, "total_tokens": 14},
                "vendor_extra": "not dropped from raw evidence",
            },
            headers={"x-request-id": "vendor-http-id"},
        )

    monkeypatch.setattr(
        "my_agent.models.providers.compatible.capture_async_client",
        lambda store, **kwargs: capture_async_client(
            store,
            transport=httpx.MockTransport(vendor),
            **kwargs,
        ),
    )
    settings = Settings(
        provider="compatible",
        compatible_base_url="https://model.test/v1",
        compatible_api_key=SecretStr(credential),
        model="local-model",
        workspace=tmp_path,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'events.db'}",
        api_capture_directory=tmp_path / "capture",
        compaction_enabled=False,
        model_context_window_tokens=65_536,
        api_bearer_token=SecretStr("workbench-access-test"),
    )
    app = create_app(settings)
    headers = {"Authorization": "Bearer workbench-access-test"}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers
        ) as client:
            started = await client.post("/v1/runs", json={"input": "verify persistence"})
            assert started.status_code == 200, started.text
            run = started.json()
            conversation = run["state"]["conversation_id"]
            result = await client.get("/v1/api-exchanges", params={"conversation_id": conversation})
            row = result.json()["items"][0]
            assert row["conversation_id"] == row["run_id"] == conversation
            model_started = next(
                event for event in run["events"] if event["type"] == "model.started"
            )
            assert row["model_call_id"] == model_started["model_call_id"]
            assert row["purpose"] == "model" and row["response_complete"]
            assert row["response_headers"]["x-request-id"] == "vendor-http-id"
            assert credential not in json.dumps(row)
            identifier = row["id"]
            request_body = await client.get(
                f"/v1/api-exchanges/{identifier}/content?direction=request"
            )
            assert request_body.json() == calls[0]
            response_body = await client.get(
                f"/v1/api-exchanges/{identifier}/body?direction=response"
            )
            assert "vendor_extra" in response_body.json()["content"]
            assert "api-exchanges" not in json.dumps(calls[0])
            assert "gateway_attempts" not in json.dumps(calls[0])

    reopened = create_app(settings)
    async with reopened.router.lifespan_context(reopened):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=reopened), base_url="http://test"
        ) as client:
            assert (await client.get("/v1/api-exchanges")).status_code == 401
            assert (
                await client.get(f"/v1/api-exchanges/{identifier}/body?direction=response")
            ).status_code == 401
            rows = (await client.get("/v1/api-exchanges", headers=headers)).json()["items"]
            assert rows[0]["id"] == identifier
            missing = await client.get(
                f"/v1/api-exchanges/{uuid4()}/body?direction=response", headers=headers
            )
            assert missing.status_code == 404
            invalid = await client.get(
                f"/v1/api-exchanges/{identifier}/body?direction=invalid", headers=headers
            )
            assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_workbench_sees_independent_evaluation_archive_and_lossless_pages(
    tmp_path: Path,
) -> None:
    capture = tmp_path / "capture"
    worker = ApiCaptureStore(capture)
    conversation = str(uuid4())
    with api_capture_scope(conversation_id=conversation, run_id=conversation, purpose="summary"):
        writer = worker.begin(
            method="POST",
            url="https://model.test/responses",
            headers={},
            body=b'{"model":"summary"}',
            provider="test",
        )
    original = ("完整数据🙂\n" * 12_000).encode()
    writer.received(original)
    writer.finish("read_failed", httpx.ReadError("stream dropped"))
    worker.close()
    app = create_app(
        Settings(
            provider="demo",
            workspace=tmp_path,
            api_capture_directory=capture,
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'different-events.db'}",
        )
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            rows = (
                await client.get("/v1/api-exchanges", params={"conversation_id": conversation})
            ).json()["items"]
            assert len(rows) == 1 and not rows[0]["response_complete"]
            identifier = rows[0]["id"]
            parts = []
            offset = 0
            while True:
                page = (
                    await client.get(
                        f"/v1/api-exchanges/{identifier}/body",
                        params={
                            "direction": "response",
                            "offset_bytes": offset,
                            "limit_bytes": 65_535,
                        },
                    )
                ).json()
                parts.append(base64.b64decode(page["content_base64"]))
                if not page["has_more"]:
                    break
                offset = page["next_offset_bytes"]
            assert b"".join(parts) == original
            download = await client.get(
                f"/v1/api-exchanges/{identifier}/content?direction=response"
            )
            assert download.content == original
            assert download.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_concurrent_and_threaded_scopes_do_not_cross_contaminate(tmp_path: Path) -> None:
    store = ApiCaptureStore(tmp_path)

    def thread_request(label: str) -> str:
        writer = store.begin(
            method="POST",
            url="https://model.test",
            headers={},
            body=label.encode(),
            provider="auxiliary",
        )
        writer.received(label.encode())
        writer.finish("completed")
        return writer.metadata["id"]

    async def task(label: str) -> str:
        with api_capture_scope(conversation_id=label, purpose="tool", tool_call_id=label):
            await asyncio.sleep(0)
            return await asyncio.to_thread(thread_request, label)

    left, right = await asyncio.gather(task("left"), task("right"))
    assert store.get(left)["conversation_id"] == store.get(left)["tool_call_id"] == "left"
    assert store.get(right)["conversation_id"] == store.get(right)["tool_call_id"] == "right"
    store.close()


@pytest.mark.asyncio
async def test_vendor_credential_echo_is_redacted_in_runtime_errors_too(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credential = "credential-echo-must-not-survive-in-events"
    monkeypatch.setattr(
        "my_agent.models.providers.compatible.capture_async_client",
        lambda store, **kwargs: capture_async_client(
            store,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    400,
                    json={"error": {"message": credential}},
                )
            ),
            **kwargs,
        ),
    )
    app = create_app(
        Settings(
            provider="compatible",
            compatible_base_url="https://model.test/v1",
            model="test",
            compatible_api_key=SecretStr(credential),
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'events.db'}",
            api_capture_directory=tmp_path / "capture",
            model_context_window_tokens=65_536,
            compaction_enabled=False,
        )
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            result = await client.post("/v1/runs", json={"input": "exercise failed call"})
            assert result.json()["state"]["status"] == "failed"
            assert credential not in result.text
            rows = (await client.get("/v1/api-exchanges")).json()["items"]
            assert len(rows) == 1 and rows[0]["status_code"] == 400
            page = await client.get(f"/v1/api-exchanges/{rows[0]['id']}/body?direction=response")
            assert credential not in page.text and "[REDACTED]" in page.text
