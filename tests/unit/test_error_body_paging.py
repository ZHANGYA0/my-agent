"""Error originals use the same recoverable, bounded delivery as tool results."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.tool_data_boundary import TOOL_DATA_PREFIX
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ApprovalDecision, ModelRequest, ModelResponse, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.adapters import exa_contents
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.builtin.exa_contents import ExaContentsTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import ResultView
from my_agent.tools.results import LocalToolResultStore
from my_agent.tools.secrets import InMemorySecretResolver, SecretDefinition


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "api_status,tag",
    [
        (200, "CRAWL_LIVECRAWL_TIMEOUT"),
        (200, "NEW_PROVIDER_DIAGNOSTIC"),
        (429, "limit"),
    ],
)
async def test_exa_original_response_survives_including_unknown_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    api_status: int,
    tag: str,
) -> None:
    async def allow(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(exa_contents, "validate_network_target", allow)
    url, key = "https://example.org/catalog", "actual-exa-secret"
    body = json.dumps(
        {
            "requestId": "public-request-id",
            "statuses": [
                {
                    "id": url,
                    "status": "error",
                    "error": {
                        "tag": tag,
                        "httpStatusCode": 504,
                        "new_diagnostic": {"retryAfter": 60},
                        "message": f"Missing api_key; echoed={key}; " + "evidence " * 1000,
                    },
                }
            ],
            "results": [],
        },
        indent=2,
    )
    client = exa_contents.ExaContentsClient(
        key,
        allowed_domains=("*",),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                api_status,
                text=body,
                headers={"Content-Type": "application/json"},
            )
        ),
    )
    with pytest.raises(ToolExecutionError) as caught:
        await DefaultToolExecutor(ToolRegistry([ExaContentsTool(client)])).execute(
            ToolCall(call_id="exa", name="exa_contents", arguments={"url": url}),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    evidence = caught.value.source_response
    assert evidence is not None
    assert evidence.excerpt == body.replace(key, "[REDACTED]")
    assert evidence.credentials_redacted and not evidence.truncated
    assert key not in (caught.value.output or "")
    assert "new_diagnostic" not in caught.value.public_summary
    if api_status == 200:
        assert "Exa API HTTP 200" in caught.value.public_summary
        assert "not a verified origin HTTP status" in caught.value.public_summary
    if tag == "CRAWL_LIVECRAWL_TIMEOUT":
        assert "provider_tag=CRAWL_LIVECRAWL_TIMEOUT" in caught.value.public_summary
        assert "does not establish" not in caught.value.public_summary


@pytest.mark.asyncio
async def test_exa_malformed_response_preserves_body_not_just_generic_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def allow(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(exa_contents, "validate_network_target", allow)
    body = "<html>Unexpected gateway response; request id 123</html>"
    client = exa_contents.ExaContentsClient(
        "actual-key",
        allowed_domains=("*",),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body)),
    )
    with pytest.raises(ToolExecutionError) as caught:
        await DefaultToolExecutor(ToolRegistry([ExaContentsTool(client)])).execute(
            ToolCall(
                call_id="invalid", name="exa_contents", arguments={"url": "https://example.org"}
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert "invalid_response" in caught.value.public_summary
    assert caught.value.source_response and caught.value.source_response.excerpt == body


@pytest.mark.asyncio
async def test_long_error_can_be_read_to_eof_and_searched_with_external_boundary(
    tmp_path: Path,
) -> None:
    secret = "known-error-body-secret"
    body = "Missing api_key\r\n" + "证据 details " * 12_000 + secret + "\nTAIL-DIAGNOSTIC"
    expected = body.replace(secret, "[REDACTED]")
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(422, text=body, headers={"Content-Type": "text/plain"})

    store = InMemoryEventStore()
    result_store = LocalToolResultStore(tmp_path / "results")
    resolver = InMemorySecretResolver(
        [
            SecretDefinition(
                name="token",
                value=SecretStr(secret),
                allowed_tools=["web_fetch"],
                allowed_domains=["api.test"],
            )
        ]
    )
    registry = ToolRegistry(
        [
            WebFetchTool(
                HttpxWebClient(
                    allow_private_networks=True,
                    allowed_domains=("api.test",),
                    transport=httpx.MockTransport(handler),
                ),
                resolver,
            ),
            ReadToolResultTool(result_store, store),
            SearchToolResultTool(result_store, store),
        ]
    )

    class Provider:
        name = "scripted"

        def __init__(self) -> None:
            self.requests: list[ModelRequest] = []
            self.parts: list[str] = []
            self.ref = ""
            self.searched = False

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            if len(self.requests) == 1:
                return ModelResponse(
                    tool_calls=[
                        ToolCall(
                            call_id="fetch",
                            name="web_fetch",
                            arguments={
                                "url": "https://api.test/data",
                                "max_bytes": 500_000,
                                "secret_headers": {"Authorization": "secret://token"},
                            },
                        )
                    ]
                )
            item = next(i for i in reversed(request.items) if i.kind == "tool_result")
            assert item.context_trust == "untrusted_external"
            assert item.content and item.content.startswith(TOOL_DATA_PREFIX)
            data = decode_tool_result(item.content.split("\n", 1)[1])
            if item.name == "tool_result_search":
                assert data["matches"] and "TAIL-DIAGNOSTIC" in data["matches"][0]["context"]
                return ModelResponse(final_text="read and searched")
            self.parts.append(data["content"])
            if item.is_error:
                assert data["status"] == "failed" and data["recoverable"]
                assert data["source_response"]["truncated"] is False
                self.ref = data["result_ref"]
            if data["has_more"]:
                return ModelResponse(
                    tool_calls=[
                        ToolCall(
                            call_id=f"read-{len(self.requests)}",
                            name="tool_result_read",
                            arguments={"ref": self.ref, "cursor": data["next_cursor"]},
                        )
                    ]
                )
            self.searched = True
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="search",
                        name="tool_result_search",
                        arguments={"ref": self.ref, "query": "TAIL-DIAGNOSTIC"},
                    )
                ]
            )

    provider = Provider()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry, result_store=result_store),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, model_context_window_tokens=262_144),
    )
    initial = [e async for e in runtime.start("Read failure", model="test", instructions="safe")]
    state = reduce_run(initial)
    assert state.pending_action_preview is not None
    resumed = [
        e
        async for e in runtime.resume(
            initial[0].run_id,
            ApprovalDecision.APPROVE,
            action_digest=state.pending_action_preview.action_digest,
        )
    ]
    events = await store.load(initial[0].run_id)
    assert reduce_run(events).output == "read and searched", (reduce_run(events).error or "")[:1500]
    failed = next(e for e in resumed if e.type == EventType.TOOL_FAILED)
    assert "".join(provider.parts) == ResultView.from_text(failed.payload["output"]).text
    assert decode_tool_result(failed.payload["output"])["source_response"]["excerpt"] == expected
    assert requests == 1 and provider.searched
    assert failed.payload["artifact_ids"]
    assert secret not in json.dumps([e.model_dump(mode="json") for e in events])
    assert provider.ref.startswith("tool-event://")


@pytest.mark.asyncio
async def test_error_capture_failure_is_explicit_and_does_not_retry_action(tmp_path: Path) -> None:
    class BrokenStore(LocalToolResultStore):
        async def save_text(self, *args: object, **kwargs: object):  # type: ignore[override]
            raise OSError("SECRET-CANNOT-BE-EXPOSED")

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, text="diagnostic " * 20_000)

    executor = DefaultToolExecutor(
        ToolRegistry(
            [
                WebFetchTool(
                    HttpxWebClient(
                        allow_private_networks=True,
                        allowed_domains=("api.test",),
                        transport=httpx.MockTransport(handler),
                    )
                )
            ]
        ),
        result_store=BrokenStore(tmp_path / "results"),
    )
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(
                call_id="error",
                name="web_fetch",
                arguments={
                    "url": "https://api.test/data",
                    "max_bytes": 500_000,
                },
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    data = decode_tool_result(caught.value.output or "{}")
    assert calls == 1 and data["capture_error"] == "OSError"
    assert data["source_response"]["excerpt"] == "diagnostic " * 20_000
    assert "next_cursor" not in data  # Executor preserves full failure output.
    assert "SECRET" not in (caught.value.output or "")
