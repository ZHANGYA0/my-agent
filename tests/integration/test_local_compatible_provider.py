from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest

from my_agent.composition.bootstrap import build_provider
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
