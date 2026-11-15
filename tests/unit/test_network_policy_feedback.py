from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from my_agent.domain.models import ToolCall
from my_agent.tools.adapters import arquivo_search, ddgs_bing_search, exa_contents, exa_search
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.builtin.web_batch import WebBatchCheckTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError
from my_agent.tools.failures import PublicNetworkPermissionError
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


@pytest.mark.parametrize(
    "url",
    [
        "https://pietromurano.org/publications.html",
        "http://127.0.0.1:1234/test",
        "http://10.0.0.1/test",
        "http://[::1]/test",
        "http://localhost/test",
    ],
)
async def test_unrestricted_network_does_not_require_allowlisting_or_dns_policy(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_dns(*args: object, **kwargs: object) -> None:
        raise AssertionError("Unrestricted mode must not perform policy DNS checks")

    monkeypatch.setattr("socket.getaddrinfo", unexpected_dns)
    await validate_network_target(url, allowed_domains=("*",), allow_private_networks=True)


async def test_denial_survives_tool_executor_with_target_and_rule(tmp_path: Path) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, text="not reached")

    client = HttpxWebClient(allowed_domains=("api.exa.ai",), transport=httpx.MockTransport(handler))
    executor = DefaultToolExecutor(ToolRegistry([WebFetchTool(client)]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(
                call_id="blocked",
                name="web_fetch",
                arguments={
                    "url": "https://pietromurano.org/publications.html?token=SECRET#SECRET",
                },
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert not requests
    failure = caught.value
    assert "network_domain_denied" in failure.public_summary
    assert failure.output is not None
    assert "SECRET" not in failure.output
    output = json.loads(failure.output)
    data = json.loads(output["source_response"]["excerpt"])
    assert data["target"] == "https://pietromurano.org/publications.html"
    assert data["rule"] == "network_allowed_domains"
    assert data["allowed_domains"] == ["api.exa.ai"]
    assert data["query_or_fragment_omitted"] is True


async def test_private_denial_reports_address_and_rule() -> None:
    with pytest.raises(PublicNetworkPermissionError) as caught:
        await validate_network_target(
            "http://127.0.0.1/test", allowed_domains=("*",), allow_private_networks=False
        )
    evidence = caught.value.source_response
    assert evidence is not None
    data = json.loads(evidence.excerpt)
    assert data["target"] == "http://127.0.0.1/test"
    assert data["rule"] == "allow_private_network_tools=false"
    assert data["resolved_addresses"] == ["127.0.0.1"]


async def test_unrestricted_fetch_and_private_redirect_deliver_real_response() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if len(requests) == 1:
            return httpx.Response(302, headers={"location": "http://127.0.0.1/final"})
        return httpx.Response(200, text="complete response", headers={"content-type": "text/plain"})

    client = HttpxWebClient(
        allowed_domains=("*",), allow_private_networks=True, transport=httpx.MockTransport(handler)
    )
    result = await client.fetch("https://unlisted.example/start", timeout_seconds=1, max_bytes=1024)
    assert requests == ["https://unlisted.example/start", "http://127.0.0.1/final"]
    assert result.body == "complete response"
    assert result.url == "http://127.0.0.1/final"


async def test_secret_redirect_denial_stays_explicit_and_never_forwards_headers() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://other.example/next?token=SECRET"})

    client = HttpxWebClient(
        allowed_domains=("*",), allow_private_networks=True, transport=httpx.MockTransport(handler)
    )
    with pytest.raises(PublicNetworkPermissionError) as caught:
        await client.fetch(
            "https://service.example/data",
            timeout_seconds=1,
            max_bytes=1024,
            headers={"Authorization": "Bearer SECRET"},
        )
    assert requests == ["https://service.example/data"]
    assert "authenticated_redirect_denied" in caught.value.public_summary
    evidence = caught.value.source_response
    assert evidence is not None
    assert "SECRET" not in evidence.excerpt
    assert json.loads(evidence.excerpt)["rule"] == "no_secret_headers_on_redirect"


async def test_batch_does_not_drop_network_denial_diagnostics(tmp_path: Path) -> None:
    tool = WebBatchCheckTool(HttpxWebClient(allowed_domains=("api.exa.ai",)))
    result = await tool.execute(
        {"urls": ["https://denied.example/path"], "needles": ["x"]},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    data = json.loads(result["results"][0]["source_response"]["excerpt"])
    assert data["target"] == "https://denied.example/path"
    assert data["rule"] == "network_allowed_domains"


@pytest.mark.parametrize("service", ["exa_search", "exa_contents", "arquivo", "ddgs"])
async def test_service_clients_use_configured_private_network_policy(
    service: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StopBeforeRequest(Exception):
        pass

    seen: list[tuple[bool, tuple[str, ...]]] = []

    async def validate(
        url: str, *, allow_private_networks: bool, allowed_domains: tuple[str, ...]
    ) -> None:
        seen.append((allow_private_networks, allowed_domains))
        raise StopBeforeRequest

    module = {
        "exa_search": exa_search,
        "exa_contents": exa_contents,
        "arquivo": arquivo_search,
        "ddgs": ddgs_bing_search,
    }[service]
    monkeypatch.setattr(module, "validate_network_target", validate)
    options = {"allow_private_networks": True, "allowed_domains": ("*",)}
    with pytest.raises(StopBeforeRequest):
        if service == "exa_search":
            await exa_search.ExaSearchClient("test", **options).search(
                "probe", max_results=1, language=None, timeout_seconds=1
            )
        elif service == "exa_contents":
            # Local source URLs are not independently blocked when policy is disabled.
            await exa_contents.ExaContentsClient("test", **options).extract(
                "http://localhost/source", mode="text", timeout_seconds=1
            )
        elif service == "arquivo":
            await arquivo_search.ArquivoSearchClient(**options).search(
                "probe", site=None, from_date=None, to_date=None, max_results=1, timeout_seconds=1
            )
        else:
            await ddgs_bing_search.DdgsBingSearchClient(**options).search(
                "probe", max_results=1, language=None, timeout_seconds=1
            )
    assert seen == [(True, ("*",))]


async def test_denial_target_and_rule_reach_next_model_request(tmp_path: Path) -> None:
    from my_agent.context.builder import DefaultContextBuilder
    from my_agent.domain.events import EventType
    from my_agent.domain.models import ApprovalDecision, ModelRequest, ModelResponse
    from my_agent.policy.default import DefaultPolicyEngine
    from my_agent.runtime.loop import AgentLoop, RunOptions
    from my_agent.runtime.reducer import reduce_run
    from my_agent.storage.in_memory_event_store import InMemoryEventStore

    class Provider:
        name = "network-feedback-probe"

        def __init__(self) -> None:
            self.requests: list[ModelRequest] = []

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            if len(self.requests) == 1:
                return ModelResponse(
                    tool_calls=[
                        ToolCall(
                            call_id="blocked",
                            name="web_fetch",
                            arguments={"url": "https://unlisted.example/path"},
                        )
                    ]
                )
            return ModelResponse(final_text="denial received")

    provider = Provider()
    registry = ToolRegistry([WebFetchTool(HttpxWebClient(allowed_domains=("api.exa.ai",)))])
    store = InMemoryEventStore()
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path, max_turns=3),
    )
    first = [event async for event in runtime.start("fetch", model="test", instructions="test")]
    state = reduce_run(first)
    assert state.pending_action_preview is not None
    resumed = [
        event
        async for event in runtime.resume(
            first[0].run_id,
            ApprovalDecision.APPROVE,
            action_digest=state.pending_action_preview.action_digest,
        )
    ]
    assert any(event.type == EventType.TOOL_FAILED for event in resumed)
    feedback = "\n".join(
        item.content or "" for item in provider.requests[1].items if item.kind == "tool_result"
    )
    assert "network_domain_denied" in feedback
    assert "https://unlisted.example/path" in feedback
    assert "network_allowed_domains" in feedback
    assert "api.exa.ai" in feedback
