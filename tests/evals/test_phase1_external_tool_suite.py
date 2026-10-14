from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, RiskLevel, ToolCall, ToolSpec
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.mcp import McpCallTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import BrowserPage, McpServerDefinition
from my_agent.tools.failures import PublicToolError, ToolFailureCode
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


class _ParallelRead:
    def __init__(self, *, wait_for_parallel: bool = True) -> None:
        self.active = 0
        self.max_active = 0
        self.release = asyncio.Event()
        self.wait_for_parallel = wait_for_parallel

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="parallel_read",
            description="Eval concurrent reads.",
            input_schema={"type": "object", "additionalProperties": False},
            output_schema={"type": "string"},
            max_concurrency=2,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments, context
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        if self.active == 2:
            self.release.set()
        try:
            if self.wait_for_parallel:
                await asyncio.wait_for(self.release.wait(), timeout=1)
            return "ok"
        finally:
            self.active -= 1


class _Provider:
    name = "external-eval"

    def __init__(self, calls: list[ToolCall]) -> None:
        self.responses = [ModelResponse(tool_calls=calls), ModelResponse(final_text="done")]

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return self.responses.pop(0)


class _FinalProvider:
    name = "external-recovery-eval"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelResponse(final_text="manual review complete")


class _Browser:
    async def render(
        self,
        url: str,
        *,
        timeout_seconds: float,
        context: ToolExecutionContext,
    ) -> BrowserPage:
        del timeout_seconds, context
        return BrowserPage(url=url, html="<html></html>")


class _Mcp:
    async def request(
        self,
        server: McpServerDefinition,
        *,
        method: str,
        params: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        del method, params, context
        return {"server": server.name}


def _runtime(tmp_path: Path, provider: _Provider, tools: list[Any]) -> AgentLoop:
    registry = ToolRegistry(tools)
    return AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=InMemoryEventStore(),
        options=RunOptions(workspace=tmp_path),
    )


async def _recovery_is_suppressed(tmp_path: Path, tool: Any, call: ToolCall) -> bool:
    store = InMemoryEventStore()
    registry = ToolRegistry([tool])
    runtime = AgentLoop(
        provider=_FinalProvider(),
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=tmp_path),
    )
    run_id: UUID = uuid4()
    model_call_id = uuid4()
    await store.append(
        run_id,
        EventType.RUN_STARTED,
        {"input": "recover", "model": "test", "instructions": "safe"},
    )
    await store.append(
        run_id,
        EventType.MODEL_STARTED,
        {"turn": 1, "provider": "test", "model": "test"},
        model_call_id=model_call_id,
    )
    await store.append(
        run_id,
        EventType.MODEL_COMPLETED,
        {"tool_calls": [call.model_dump(mode="json")]},
        model_call_id=model_call_id,
    )
    approval_id = uuid4()
    await store.append(
        run_id,
        EventType.TOOL_PROPOSED,
        {"call": call.model_dump(mode="json")},
    )
    digest = "b" * 64
    preview = {
        "summary": "Approved recovery fixture.",
        "details": {},
        "diff": None,
        "action_digest": digest,
    }
    await store.append(
        run_id,
        EventType.TOOL_ACTION_PREVIEWED,
        {"call": call.model_dump(mode="json"), "preview": preview, "action_digest": digest},
    )
    await store.append(
        run_id,
        EventType.TOOL_APPROVAL_REQUIRED,
        {
            "call": call.model_dump(mode="json"),
            "reason": "R2 approval",
            "stage": "approval",
            "preview": preview,
            "action_digest": digest,
        },
        approval_id=approval_id,
    )
    await store.append(
        run_id,
        EventType.RUN_PAUSED,
        {"reason": "tool_approval_required", "call_id": call.call_id},
        approval_id=approval_id,
    )
    await store.append(
        run_id,
        EventType.TOOL_APPROVED,
        {
            "call": call.model_dump(mode="json"),
            "source": "user",
            "stage": "approval",
            "action_digest": digest,
        },
        approval_id=approval_id,
    )
    await store.append(
        run_id,
        EventType.TOOL_STARTED,
        {
            "call": call.model_dump(mode="json"),
            "idempotency_key": f"{run_id}:{call.call_id}",
            "contract": AgentLoop._tool_contract_snapshot(tool.spec),
        },
    )

    emitted = [event async for event in runtime.recover(run_id)]
    suppressed = next(event for event in emitted if event.type == EventType.TOOL_FAILED)
    return (
        suppressed.payload.get("error_code") == "duplicate_execution_suppressed"
        and EventType.TOOL_PROGRESS not in [event.type for event in emitted]
        and emitted[-1].type == EventType.RUN_COMPLETED
    )


@pytest.mark.asyncio
async def test_versioned_external_tool_cases(tmp_path: Path) -> None:
    cases: list[dict[str, Any]] = json.loads(
        Path(__file__).with_name("phase1_external_tool_cases.json").read_text(encoding="utf-8")
    )

    async def response(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 2_000)

    web = WebFetchTool(
        HttpxWebClient(
            allow_private_networks=True,
            allowed_domains=("example.test",),
            transport=httpx.MockTransport(response),
        )
    )
    with pytest.raises(PublicToolError) as bounded:
        await web.execute(
            {"url": "https://example.test", "max_bytes": 1_024},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    private_denied = False
    try:
        await validate_network_target(
            "http://127.0.0.1/private",
            allow_private_networks=False,
            allowed_domains=("127.0.0.1",),
        )
    except PermissionError:
        private_denied = True

    browser = BrowserRenderTool(_Browser())
    current_server = McpServerDefinition(name="current", executable="server")
    legacy_server = McpServerDefinition(
        name="legacy",
        executable="server",
        protocol_version="2025-11-25",
    )
    mcp = McpCallTool(_Mcp(), [current_server, legacy_server])

    parallel_tool = _ParallelRead()
    parallel_calls = [
        ToolCall(call_id="one", name="parallel_read"),
        ToolCall(call_id="two", name="parallel_read"),
    ]
    parallel_events = [
        event
        async for event in _runtime(tmp_path, _Provider(parallel_calls), [parallel_tool]).start(
            "parallel", model="test", instructions="safe"
        )
    ]

    mixed_safe = _ParallelRead(wait_for_parallel=False)
    mixed_events = [
        event
        async for event in _runtime(
            tmp_path,
            _Provider(
                [
                    ToolCall(call_id="safe", name="parallel_read"),
                    ToolCall(
                        call_id="external",
                        name="web_fetch",
                        arguments={"url": "https://example.test"},
                    ),
                ]
            ),
            [mixed_safe, web],
        ).start("mixed", model="test", instructions="safe")
    ]
    external_recovery = all(
        [
            await _recovery_is_suppressed(
                tmp_path,
                web,
                ToolCall(
                    call_id="recover-web",
                    name="web_fetch",
                    arguments={"url": "https://example.test"},
                ),
            ),
            await _recovery_is_suppressed(
                tmp_path,
                browser,
                ToolCall(
                    call_id="recover-browser",
                    name="browser_render",
                    arguments={"url": "https://example.test"},
                ),
            ),
            await _recovery_is_suppressed(
                tmp_path,
                mcp,
                ToolCall(
                    call_id="recover-mcp",
                    name="mcp_call",
                    arguments={"server": "current", "tool": "read"},
                ),
            ),
        ]
    )

    results = {
        "web_boundary": web.spec.risk_level == RiskLevel.R2_EXTERNAL_OR_COMMAND
        and "network:http:read" in web.spec.resource_scopes
        and private_denied
        and bounded.value.code == ToolFailureCode.SOURCE_RESPONSE_TRUNCATED
        and "reduce" in bounded.value.public_summary,
        "browser_boundary": browser.spec.risk_level == RiskLevel.R2_EXTERNAL_OR_COMMAND
        and browser.spec.side_effect_type.value == "browser"
        and "network:http:read" in browser.spec.resource_scopes,
        "mcp_boundary": mcp.spec.input_schema["properties"]["server"]["enum"]
        == ["current", "legacy"]
        and current_server.protocol_version == "2026-07-28"
        and legacy_server.protocol_version == "2025-11-25",
        "safe_parallel": parallel_tool.max_active == 2
        and [event.sequence for event in parallel_events]
        == sorted(event.sequence for event in parallel_events)
        and parallel_events[-1].type == EventType.RUN_COMPLETED,
        "unsafe_serial": mixed_safe.max_active == 1
        and mixed_events[-1].type == EventType.RUN_PAUSED
        and next(
            index
            for index, event in enumerate(mixed_events)
            if event.type == EventType.TOOL_COMPLETED
        )
        < next(
            index
            for index, event in enumerate(mixed_events)
            if event.type == EventType.TOOL_APPROVAL_REQUIRED
        ),
        "external_recovery": external_recovery,
    }

    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
