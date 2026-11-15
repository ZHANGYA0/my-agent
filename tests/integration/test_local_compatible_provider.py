from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest

from my_agent.apps import cli
from my_agent.apps.tui import ModelOption
from my_agent.composition.bootstrap import build_container, build_provider
from my_agent.composition.settings import Settings
from my_agent.domain.models import (
    ModelInputItem,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelRoute,
)
from my_agent.models.routing import RouteCandidate, RoutedModelProvider


class _Server(ThreadingHTTPServer):
    requests: list[dict[str, Any]]


class _CompatibleHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        request_body = json.loads(self.rfile.read(length))
        cast(_Server, self.server).requests.append(
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "body": request_body,
            }
        )
        response = json.dumps(
            {
                "id": "chatcmpl-local-1",
                "object": "chat.completion",
                "created": 1,
                "model": request_body["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "LOCAL_COMPATIBLE_OK",
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 2,
                    "total_tokens": 6,
                },
            }
        ).encode()
        if self.path.endswith("/responses"):
            response = json.dumps(
                {
                    "id": "resp-catalog",
                    "object": "response",
                    "created_at": 1,
                    "model": request_body["model"],
                    "status": "completed",
                    "output": [
                        {
                            "id": "msg-catalog",
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": "LOCAL_COMPATIBLE_OK",
                                    "annotations": [],
                                }
                            ],
                        }
                    ],
                    "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6},
                }
            ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, format: str, *args: Any) -> None:
        del format, args


@pytest.fixture
def compatible_endpoint() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    server = _Server(("127.0.0.1", 0), _CompatibleHandler)
    server.requests = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", server.requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class _UnavailableProvider:
    name = "unavailable"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        raise TimeoutError("local primary unavailable")


def _route(route_id: str, provider: str, model: str, priority: int) -> ModelRoute:
    return ModelRoute(
        route_id=route_id,
        catalog_version="local-compatible-v1",
        provider=provider,
        model=model,
        capabilities=ModelProviderCapabilities(tool_calling=True),
        max_task_difficulty="complex",
        priority=priority,
    )


@pytest.mark.asyncio
async def test_real_local_compatible_endpoint_is_a_safe_fallback(
    compatible_endpoint: tuple[str, list[dict[str, Any]]],
) -> None:
    raw_cases: list[dict[str, Any]] = json.loads(
        Path(__file__)
        .parents[1]
        .joinpath("evals", "phase1_provider_compatibility_cases.json")
        .read_text(encoding="utf-8")
    )
    assert len(raw_cases) == 1
    case = raw_cases[0]
    base_url, requests = compatible_endpoint
    key_marker = "LOCAL-TEST-KEY-NOT-IN-EVENTS"
    compatible = build_provider(
        Settings(
            provider="compatible",
            model="local-test-model",
            compatible_base_url=base_url,
            compatible_api_key=key_marker,
        )
    )
    router = RoutedModelProvider(
        [
            RouteCandidate(
                _route("primary", "openai", "unavailable-model", 10),
                _UnavailableProvider(),
            ),
            RouteCandidate(
                _route("local", "compatible", "local-test-model", 20),
                compatible,
            ),
        ]
    )

    events = [
        event
        async for event in router.stream(
            ModelRequest(
                model="auto",
                instructions="safe",
                items=[ModelInputItem.message("user", str(case["input"]))],
            )
        )
    ]

    assert [event.type for event in events[:2]] == ["route_selected", "route_fallback"]
    assert events[-1].response is not None
    assert events[-1].response.final_text == case["expected_output"]
    assert events[-1].response.provider_metadata["routing"] == {
        "route_id": "local",
        "catalog_version": "local-compatible-v1",
        "provider": "compatible",
        "model": "local-test-model",
        "fallback_count": 1,
        "pricing_version": None,
    }
    assert requests[0]["path"] == "/v1/chat/completions"
    assert requests[0]["body"]["model"] == "local-test-model"
    assert requests[0]["body"]["messages"][0] == {"role": "system", "content": "safe"}
    assert requests[0]["authorization"] == f"Bearer {key_marker}"
    assert key_marker not in repr(events)
    assert all(case["success_conditions"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "api,path,limit_field",
    [
        ("openai-completions", "/v1/chat/completions", "max_tokens"),
        ("openai-responses", "/v1/responses", "max_output_tokens"),
    ],
)
async def test_catalog_provider_uses_real_protocol_endpoint_and_credentials(
    compatible_endpoint: tuple[str, list[dict[str, Any]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api: str,
    path: str,
    limit_field: str,
) -> None:
    base_url, requests = compatible_endpoint
    config = tmp_path / "models.json"
    config.write_text(
        json.dumps(
            {
                "providers": {
                    "coding-plan": {
                        "api": api,
                        "baseUrl": base_url,
                        "apiKey": "$CATALOG_INTEGRATION_KEY",
                        "models": [
                            {
                                "id": "custom-model",
                                "apiModel": "wire-model",
                                "contextWindow": 32_768,
                                "maxTokens": 8192,
                            }
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("my_agent.composition.model_catalog.models_file", lambda: config)
    monkeypatch.setenv("CATALOG_INTEGRATION_KEY", "catalog-secret-marker")
    provider = build_provider(Settings(provider="coding-plan", model="custom-model"))
    response = await provider.generate(
        ModelRequest(
            model="custom-model",
            instructions="safe",
            max_output_tokens=128,
            items=[ModelInputItem.message("user", "hello")],
        )
    )
    assert response.final_text == "LOCAL_COMPATIBLE_OK"
    assert response.provider_metadata["provider"] == "coding-plan"
    assert requests[0]["path"] == path
    assert requests[0]["body"]["model"] == "wire-model"
    assert requests[0]["body"][limit_field] == 128
    assert requests[0]["authorization"] == "Bearer catalog-secret-marker"
    assert "catalog-secret-marker" not in repr(response)


@pytest.mark.asyncio
async def test_catalog_configuration_runs_through_agent_and_redacts_archive(
    compatible_endpoint: tuple[str, list[dict[str, Any]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, requests = compatible_endpoint
    config = tmp_path / "models.json"
    config.write_text(
        json.dumps(
            {
                "providers": {
                    "coding-plan": {
                        "api": "openai-completions",
                        "baseUrl": base_url,
                        "apiKey": "$CATALOG_RUNTIME_KEY",
                        "models": [
                            {"id": "custom-model", "contextWindow": 131_072, "maxTokens": 128}
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("my_agent.composition.model_catalog.models_file", lambda: config)
    monkeypatch.setenv("CATALOG_RUNTIME_KEY", "catalog-runtime-secret")
    archive = tmp_path / "capture"
    settings = Settings(
        provider="coding-plan",
        model="custom-model",
        workspace=tmp_path,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'events.db'}",
        api_capture_directory=archive,
    )
    container = await build_container(settings)
    try:
        events = [
            event
            async for event in container.runtime.start(
                "hello",
                model=settings.resolved_model,
                instructions="safe",
            )
        ]
        assert events[-1].type == "run.completed"
        assert requests[0]["body"]["max_tokens"] == 128
        assert "catalog-runtime-secret" not in repr(events)
    finally:
        await container.close()
    files = [file for file in archive.rglob("*") if file.is_file()]
    assert files
    assert all(b"catalog-runtime-secret" not in file.read_bytes() for file in files)


def test_tui_selection_changes_real_endpoint_key_and_model_budget_with_history(
    compatible_endpoint: tuple[str, list[dict[str, Any]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from my_agent.apps import tui

    base_url, requests = compatible_endpoint
    config = tmp_path / "models.json"
    config.write_text(
        json.dumps(
            {
                "providers": {
                    "primary": {
                        "api": "openai-completions",
                        "baseUrl": base_url,
                        "apiKey": "primary-test-key",
                        "models": [
                            {"id": "shared-model", "contextWindow": 131_072, "maxTokens": 128},
                        ],
                    },
                    "alternate": {
                        "api": "openai-completions",
                        "baseUrl": base_url.replace("/v1", "/alternate/v1"),
                        "apiKey": "alternate-test-key",
                        "models": [
                            {
                                "id": "shared-model",
                                "input": ["text", "image"],
                                "contextWindow": 1_048_576,
                                "maxTokens": 256,
                            },
                        ],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("my_agent.composition.model_catalog.models_file", lambda: config)
    monkeypatch.setenv("MY_AGENT_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'events.db'}")

    async def fake_terminal(service: Any, observability: Any, **kwargs: Any) -> None:
        del observability
        first = await service.start(
            "Remember the first message.",
            model="shared-model",
            instructions="test",
            workspace=tmp_path,
        )
        select = kwargs["select_model"]
        selected = await select(ModelOption("alternate", "shared-model"))
        second = await selected.service.follow_up(
            first.state.conversation_id,
            "Continue with the next provider.",
            model="shared-model",
            instructions="test",
        )
        assert second.state.conversation_id == first.state.conversation_id
        assert second.state.budget.max_output_tokens_per_call == 256
        specs = {spec.name for spec in selected.service._runtime.tool_specs}
        assert "view_image" in specs
        assert selected.service._runtime._options.model_context_window_tokens == 1_048_576
        view = await selected.service.get_conversation(first.state.conversation_id)
        assert len(view.conversation.runs) == 2
        assert any(
            "Remember the first message." in str(message)
            for message in requests[1]["body"]["messages"]
        )
        restored = await select(ModelOption("primary", "shared-model"))
        assert restored.service is service

    monkeypatch.setattr(tui, "run_terminal_agent", fake_terminal)
    cli._launch_tui(tmp_path, "primary", "shared-model")
    assert [request["path"] for request in requests] == [
        "/v1/chat/completions",
        "/alternate/v1/chat/completions",
    ]
    assert [request["authorization"] for request in requests] == [
        "Bearer primary-test-key",
        "Bearer alternate-test-key",
    ]
    assert [request["body"]["max_tokens"] for request in requests] == [128, 256]
