from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.adapters import exa_contents
from my_agent.tools.adapters.exa_contents import ExaContentsClient
from my_agent.tools.builtin.exa_contents import ExaContentsTool
from my_agent.tools.builtin.results import ReadToolResultTool, SearchToolResultTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.failures import PublicToolError, ToolFailureCode
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import result_fits
from my_agent.tools.results import LocalToolResultStore


@pytest.mark.asyncio
async def test_full_extraction_saved_once_and_tail_read_without_refetch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def allow_endpoint(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(exa_contents, "validate_network_target", allow_endpoint)
    target = "https://example.org/large-data"
    content = "header\n" + "文🙂" * 600_000 + "\nUNIQUE_TAIL_SENTINEL\n"
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "statuses": [{"id": target, "status": "success", "source": "cached"}],
                "results": [{"url": target, "text": content}],
            },
        )

    tool = ExaContentsTool(
        ExaContentsClient(
            "test-key",
            allowed_domains=("*",),
            transport=httpx.MockTransport(handler),
        )
    )
    assert "offset_chars" not in tool.spec.input_schema["properties"]
    store = LocalToolResultStore(tmp_path / "artifacts")
    executor = DefaultToolExecutor(ToolRegistry([tool]), result_store=store)
    run_id = uuid4()
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)
    call = ToolCall(
        call_id="whole-result", name="exa_contents", arguments={"url": target, "mode": "text"}
    )
    outcome = await executor.execute_with_artifacts(call, context)
    envelope = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result(call.call_id, call.name, outcome.output), run_id, tool.spec
        ).content
        or "{}"
    )
    assert len(requests) == 1
    assert requests[0] == {"urls": [target], "text": True}
    assert envelope["delivery_status"] == "partial" and envelope["has_more"]
    assert envelope["total_characters"] == len(content)
    assert envelope["source_coverage"] == "unverified"
    assert "next_offset_chars" not in envelope
    assert "extraction_page_truncated" not in envelope
    assert "local display" in envelope["guidance"].lower()
    assert result_fits(call.name, call.call_id, max_bytes=tool.spec.max_result_bytes)(envelope)
    stored = await store.read_text(
        f"tool-result://{run_id}/{outcome.artifacts[0].sha256}",
        run_id=run_id,
        offset_bytes=0,
        limit_bytes=envelope["total_bytes"],
    )
    saved = decode_tool_result(stored.content)
    assert saved["content"] == content
    assert "truncated" not in saved

    events = InMemoryEventStore()
    await events.append(
        run_id,
        EventType.TOOL_COMPLETED,
        {
            "call": call.model_dump(mode="json"),
            "output": outcome.output,
            "artifact_ids": [artifact.artifact_id for artifact in outcome.artifacts],
            "output_format": "complete-v1",
        },
    )
    searcher = SearchToolResultTool(store, events)
    reader = ReadToolResultTool(store, events)
    found = await searcher.execute(
        {"ref": envelope["result_ref"], "query": "UNIQUE_TAIL_SENTINEL"}, context
    )
    while not found["matches"] and found["has_more"]:
        found = await searcher.execute(
            {
                "ref": envelope["result_ref"],
                "query": "UNIQUE_TAIL_SENTINEL",
                "cursor": found["next_cursor"],
            },
            context,
        )
    page = await reader.execute(
        {"ref": envelope["result_ref"], "cursor": found["matches"][0]["read_cursor"]}, context
    )
    assert "UNIQUE_TAIL_SENTINEL" in page["content"]
    assert result_fits("tool_result_read")(page)
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_response_larger_than_old_eight_mib_limit_is_not_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def allow_endpoint(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(exa_contents, "validate_network_target", allow_endpoint)
    target = "https://example.org/large-response"
    content = "A" * (9 * 1024 * 1024) + "TAIL"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "statuses": [{"id": target, "status": "success"}],
                "results": [{"url": target, "text": content}],
            },
        )

    client = ExaContentsClient(
        "test-key", allowed_domains=("*",), transport=httpx.MockTransport(handler)
    )
    result = await client.extract(target, mode="text", timeout_seconds=1)
    assert result["content"] == content


def test_resource_bounds_are_wide_but_finite() -> None:
    assert exa_contents._MAX_RESPONSE_BYTES == 64 * 1024 * 1024
    assert not hasattr(exa_contents, "_MAX_TEXT_CHARACTERS")


@pytest.mark.asyncio
@pytest.mark.parametrize("over_limit", [False, True])
async def test_transport_boundary_accepts_complete_result_or_fails_explicitly(
    monkeypatch: pytest.MonkeyPatch,
    over_limit: bool,
) -> None:
    async def allow_endpoint(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(exa_contents, "validate_network_target", allow_endpoint)
    target = "https://example.org/boundary"
    raw = json.dumps(
        {
            "statuses": [{"id": target, "status": "success"}],
            "results": [{"url": target, "text": "full content including tail"}],
        }
    ).encode()
    monkeypatch.setattr(exa_contents, "_MAX_RESPONSE_BYTES", len(raw) - int(over_limit))

    class ChunkedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield raw[:40]
            yield raw[40:]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=ChunkedBody())

    client = ExaContentsClient(
        "test-key", allowed_domains=("*",), transport=httpx.MockTransport(handler)
    )
    if over_limit:
        with pytest.raises(PublicToolError) as error:
            await client.extract(target, mode="text", timeout_seconds=1)
        assert error.value.code == ToolFailureCode.RESPONSE_TOO_LARGE
    else:
        result = await client.extract(target, mode="text", timeout_seconds=1)
        assert result["content"] == "full content including tail"


@pytest.mark.asyncio
async def test_short_successful_extraction_never_claims_source_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def allow_endpoint(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(exa_contents, "validate_network_target", allow_endpoint)
    target = "https://example.org/possibly-clipped"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "statuses": [{"id": target, "status": "success"}],
                "results": [{"url": target, "text": "x" * 1000}],
            },
        )

    tool = ExaContentsTool(
        ExaContentsClient(
            "test-key",
            allowed_domains=("*",),
            transport=httpx.MockTransport(handler),
        )
    )
    result = await tool.execute(
        {"url": target, "mode": "text"}, ToolExecutionContext(run_id=uuid4(), workspace=Path.cwd())
    )
    assert result["extraction_may_be_truncated"] is True
    assert result["extraction_limit_characters"] is None
    assert result["source_coverage"] == "unverified"
    assert len(result["content"]) == 1000
    assert "saved tool result only" in result["coverage_guidance"]
    assert "tool_result_read/ref/cursor" in result["coverage_guidance"]
