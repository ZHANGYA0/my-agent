from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, ToolCall, ToolSpec
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.policy.protocol import PolicyDecision, PolicyOutcome
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.archive import WebArchiveSearchTool
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.builtin.download import WebDownloadTool
from my_agent.tools.builtin.exa_contents import ExaContentsTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.builtin.web_batch import WebBatchCheckTool
from my_agent.tools.executor import DefaultToolExecutor, ToolArgumentsError
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class NetworkProbe:
    def __init__(self, *, network: bool = True) -> None:
        self.calls = 0
        self.network = network

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="record_probe",
            description="Read the supplied URL without changing it.",
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "urls": {"type": "array", "items": {"type": "string"}},
                    "max_bytes": {"type": "integer"},
                },
                "additionalProperties": False,
            },
            resource_scopes=["network:http:read"] if self.network else [],
            record_page_url_fields=["url", "urls"] if self.network else [],
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> Any:
        self.calls += 1
        return arguments


@pytest.mark.parametrize(
    "query",
    [
        "per_page=2001",
        "page_size=20000",
        "pageSize=30000",
        "perPage=2001",
        "page%5Bsize%5D=2001",
        "PER_PAGE=2001",
        "per_page=500&per_page=2001",
        "per_page=00002001",
    ],
)
def test_record_page_policy_rejects_explicit_oversized_counts(query: str) -> None:
    tool = NetworkProbe()
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    with pytest.raises(ToolArgumentsError, match="record_page_size_exceeded") as error:
        executor.validate(
            ToolCall(
                call_id="oversized",
                name=tool.spec.name,
                arguments={"url": "https://example.test/records?" + query},
            )
        )
    message = str(error.value)
    assert "500" in message and "2000" in message
    assert "continuation" in message
    assert "not sent" in message
    assert "local runtime" in message
    assert "not a service response" in message
    assert tool.calls == 0


@pytest.mark.parametrize(
    "query",
    [
        "per_page=500",
        "per_page=2000",
        "page_size=A4",
        "limit=9000",
        "size=8000",
        "page=30000",
        "offset=90000",
        "count=99999",
        "width=10000",
        "show=3000",
        "next=https%3A%2F%2Fother.test%2F%3Fper_page%3D9000",
        "q=per_page%3D9000",
        "per_page=service_default",
    ],
)
def test_record_policy_does_not_guess_unrelated_units_or_nested_urls(query: str) -> None:
    executor = DefaultToolExecutor(ToolRegistry([NetworkProbe()]))
    executor.validate(
        ToolCall(
            call_id="valid",
            name="record_probe",
            arguments={
                "url": "https://example.test/data?" + query,
                "max_bytes": 50_000_000,
            },
        )
    )


def test_record_policy_checks_entire_batch_without_printing_url_secrets() -> None:
    executor = DefaultToolExecutor(ToolRegistry([NetworkProbe()]))
    with pytest.raises(ToolArgumentsError) as error:
        executor.validate(
            ToolCall(
                call_id="batch",
                name="record_probe",
                arguments={
                    "urls": [
                        "https://example.test/?per_page=500",
                        "https://example.test/?token=PRIVATE&per_page=9000",
                    ],
                },
            )
        )
    assert "urls[1]" in str(error.value)
    assert "PRIVATE" not in str(error.value)


@pytest.mark.asyncio
async def test_rejected_request_is_not_sent_and_repaired_request_is_unchanged(
    tmp_path: Path,
) -> None:
    tool = NetworkProbe()
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    with pytest.raises(ToolArgumentsError):
        await executor.execute(
            ToolCall(
                call_id="bad",
                name=tool.spec.name,
                arguments={
                    "url": "https://example.test/data?per_page=20000",
                },
            ),
            context,
        )
    assert tool.calls == 0
    arguments = {"url": "https://example.test/data?per_page=500&page=2", "max_bytes": 900000}
    output = json.loads(
        await executor.execute(
            ToolCall(call_id="repaired", name=tool.spec.name, arguments=arguments), context
        )
    )
    assert output == arguments
    assert tool.calls == 1


def test_record_policy_does_not_apply_to_local_results() -> None:
    tool = NetworkProbe(network=False)
    DefaultToolExecutor(ToolRegistry([tool])).validate(
        ToolCall(
            call_id="local",
            name=tool.spec.name,
            arguments={"url": "https://example.test/data?per_page=20000"},
        )
    )


def test_archive_lookup_url_is_an_identifier_not_a_record_request() -> None:
    # This URL identifies a historical capture; the tool does not fetch its live records.
    tool = WebArchiveSearchTool(cast(Any, None))
    DefaultToolExecutor(ToolRegistry([tool])).validate(
        ToolCall(
            call_id="lookup",
            name=tool.spec.name,
            arguments={"url": "https://example.test/records?per_page=20000", "max_results": 5},
        )
    )


@pytest.mark.parametrize("kind", ["fetch", "download", "batch", "render", "interact", "exa"])
def test_retrieval_tools_explicitly_declare_guarded_url_fields(kind: str) -> None:
    tools: dict[str, Any] = {
        "fetch": WebFetchTool(cast(Any, None)),
        "download": WebDownloadTool(cast(Any, None)),
        "batch": WebBatchCheckTool(cast(Any, None)),
        "render": BrowserRenderTool(cast(Any, None)),
        "interact": BrowserInteractTool(cast(Any, None)),
        "exa": ExaContentsTool(cast(Any, None)),
    }
    tool = tools[kind]
    url = "https://example.test/records?per_page=20000"
    arguments: dict[str, Any] = {"url": url}
    if kind == "download":
        arguments["path"] = "records.json"
    elif kind == "batch":
        arguments = {"urls": [url], "needles": ["riverstone"]}
    elif kind == "interact":
        arguments["steps"] = [{"action": "wait", "wait_ms": 1}]
    assert tool.spec.record_page_url_fields == (["urls"] if kind == "batch" else ["url"])
    with pytest.raises(ToolArgumentsError, match="record_page_size_exceeded"):
        DefaultToolExecutor(ToolRegistry([tool])).validate(
            ToolCall(call_id="guarded", name=tool.spec.name, arguments=arguments)
        )


def test_guard_metadata_is_not_a_model_argument_or_provider_api_field() -> None:
    spec = NetworkProbe().spec
    provider = OpenAIResponsesProvider(api_key="offline-fixture")
    arguments = provider._request_arguments(
        ModelRequest(model="test", instructions="test", items=[], tools=[spec])
    )
    assert "record_page_url_fields" not in str(arguments)
    assert arguments["tools"][0]["parameters"] == spec.input_schema


@pytest.mark.asyncio
async def test_runtime_delivers_page_error_and_repair_before_policy_or_io(tmp_path: Path) -> None:
    tool = NetworkProbe()
    policy_calls: list[str] = []

    class Policy:
        async def evaluate(
            self,
            spec: ToolSpec,
            call: ToolCall,
            context: ToolExecutionContext,
        ) -> PolicyDecision:
            policy_calls.append(call.call_id)
            return PolicyDecision(outcome=PolicyOutcome.ALLOW, reason="controlled fixture")

    class Provider:
        name = "page-recovery-fixture"

        def __init__(self) -> None:
            self.requests: list[ModelRequest] = []

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            if len(self.requests) == 1:
                return ModelResponse(
                    tool_calls=[
                        ToolCall(
                            call_id="oversized",
                            name="record_probe",
                            arguments={
                                "url": "https://example.test/records?per_page=20000",
                            },
                        )
                    ]
                )
            if len(self.requests) == 2:
                errors = [
                    item for item in request.items if item.kind == "tool_result" and item.is_error
                ]
                assert len(errors) == 1
                assert "record_page_size_exceeded" in errors[0].content
                assert "not sent" in errors[0].content
                assert policy_calls == [] and tool.calls == 0
                return ModelResponse(
                    tool_calls=[
                        ToolCall(
                            call_id="repaired",
                            name="record_probe",
                            arguments={
                                "url": "https://example.test/records?per_page=500&page=1",
                            },
                        )
                    ]
                )
            assert tool.calls == 1
            return ModelResponse(final_text="done")

    provider = Provider()
    registry = ToolRegistry([tool])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=Policy(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
    )
    events = [
        event
        async for event in runtime.start(
            "read records", model="test", instructions="controlled fixture"
        )
    ]
    assert policy_calls == ["repaired"]
    assert events[-1].type == EventType.RUN_COMPLETED
    assert len(provider.requests) == 3
