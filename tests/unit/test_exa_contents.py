from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from my_agent.domain.models import ToolCall
from my_agent.tools.adapters import exa_contents
from my_agent.tools.adapters.exa_contents import ExaContentsClient
from my_agent.tools.builtin.exa_contents import ExaContentsTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


def test_extraction_mode_enum_declares_type_on_both_contracts() -> None:
    tool = ExaContentsTool(ExaContentsClient("test-key", allowed_domains=("*",)))
    for schema in (tool.spec.input_schema, tool.spec.output_schema):
        assert schema["properties"]["mode"] == {
            "type": "string", "enum": ["highlights", "text"],
        }


@pytest.mark.asyncio
async def test_long_exa_document_can_be_paginated_before_model_ingestion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def allow_endpoint(*args: object, **kwargs: object) -> None:
        del args, kwargs

    monkeypatch.setattr(exa_contents, "validate_network_target", allow_endpoint)
    target = "https://example.org/long-book.pdf"
    content = "A" * 950_000 + "文" * 49_997 + "END"

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json={
            "statuses": [{"id": target, "status": "success", "source": "cached"}],
            "results": [{"url": target, "text": content}],
        })

    tool = ExaContentsTool(ExaContentsClient(
        "test-key", allowed_domains=("*",), transport=httpx.MockTransport(handler),
    ))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    first = await tool.execute({"url": target, "mode": "text"}, context)
    last = await tool.execute(
        {"url": target, "mode": "text", "offset_chars": 900_000}, context,
    )
    assert len(first["content"]) == 100_000
    assert first["truncated"] is True
    assert first["total_characters"] == len(content)
    assert last["content"] == content[900_000:]
    assert last["next_offset_chars"] is None
    assert last["extraction_may_be_truncated"] is True
    assert last["extraction_limit_characters"] == 1_000_000
    assert "missing later content is unknown" in last["coverage_guidance"]
    store = LocalToolResultStore(tmp_path / "results")
    executor = DefaultToolExecutor(ToolRegistry([tool]), result_store=store)
    outcome = await executor.execute_with_artifacts(ToolCall(
        call_id="long-document", name="exa_contents", arguments={"url": target, "mode": "text"},
    ), context)
    envelope = json.loads(outcome.output)
    assert envelope["truncated"] is True
    assert envelope["next_offset_chars"] == first["next_offset_chars"]
    assert envelope["total_characters"] == len(content)
    assert envelope["extraction_page_truncated"] is True
    assert envelope["extraction_may_be_truncated"] is True
    assert envelope["source"] == "cached"
    assert "not verified full source coverage" in envelope["coverage_guidance"]
    from my_agent.tools.result_paging import result_fits

    assert result_fits("exa_contents")(envelope)
    assert "tail_preview" not in envelope
    assert envelope["next_cursor"] is not None
    recovered = await store.read_text(
        envelope["result_ref"], run_id=context.run_id, offset_bytes=0, limit_bytes=110_000,
    )
    assert json.loads(recovered.content) == first


@pytest.mark.asyncio
async def test_exa_contents_transport_is_still_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    async def allow_endpoint(*args: object, **kwargs: object) -> None:
        del args, kwargs

    monkeypatch.setattr(exa_contents, "validate_network_target", allow_endpoint)

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, content=b"A" * (8 * 1024 * 1024 + 1))

    client = ExaContentsClient(
        "test-key", allowed_domains=("*",), transport=httpx.MockTransport(handler),
    )
    with pytest.raises(RuntimeError, match="exceeded the size limit"):
        await client.extract("https://example.org/huge", mode="text", timeout_seconds=1)


@pytest.mark.asyncio
async def test_exa_contents_extracts_exact_url_with_bounded_pages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def allow_endpoint(*args: object, **kwargs: object) -> None:
        del args, kwargs

    monkeypatch.setattr(exa_contents, "validate_network_target", allow_endpoint)
    target = "https://example.org/script.pdf"
    calls: list[dict[str, object]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://api.exa.ai/contents"
        assert request.headers["x-api-key"] == "test-key"
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={
            "statuses": [{"id": target, "status": "success", "source": "cached"}],
            "results": [{"url": target, "text": "A" * 100_005, "highlights": ["Scene 1"]}],
        })

    client = ExaContentsClient(
        "test-key", allowed_domains=("*",),
        transport=httpx.MockTransport(handler),
    )
    tool = ExaContentsTool(client)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    highlights = await tool.execute({"url": target}, context)
    assert highlights["content"] == "Scene 1"
    assert calls[-1] == {"urls": [target], "highlights": True}

    first = await tool.execute({"url": target, "mode": "text"}, context)
    second = await tool.execute(
        {"url": target, "mode": "text", "offset_chars": first["next_offset_chars"]}, context
    )
    assert calls[-1] == {"urls": [target], "text": {"maxCharacters": 1_000_000}}
    assert len(first["content"]) == 100_000
    assert first["truncated"] is True
    assert first["extraction_may_be_truncated"] is False
    assert second["content"] == "AAAAA"
    assert second["next_offset_chars"] is None

    with pytest.raises(PermissionError, match="Non-public IP"):
        await client.extract("https://127.0.0.1/private", mode="text", timeout_seconds=1)


@pytest.mark.asyncio
async def test_exa_contents_checks_per_url_status(monkeypatch: pytest.MonkeyPatch) -> None:
    async def allow_endpoint(*args: object, **kwargs: object) -> None:
        del args, kwargs

    monkeypatch.setattr(exa_contents, "validate_network_target", allow_endpoint)
    target = "https://example.org/missing"

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json={
            "statuses": [{"id": target, "status": "error"}],
            "results": [],
        })

    client = ExaContentsClient(
        "test-key", allowed_domains=("example.org", "api.exa.ai"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(RuntimeError, match="could not extract"):
        await client.extract(target, mode="highlights", timeout_seconds=1)


@pytest.mark.asyncio
async def test_exa_image_discovery_is_opt_in_bounded_and_preserves_alt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def allow_endpoint(*args: object, **kwargs: object) -> None:
        del args, kwargs

    monkeypatch.setattr(exa_contents, "validate_network_target", allow_endpoint)
    target = "https://example.org/exhibition"
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "statuses": [{"id": target, "status": "success", "source": "cached"}],
            "results": [{"url": target, "highlights": ["Exhibition"], "extras": {
                "richImageLinks": [
                    {"url": "javascript:alert(1)", "alt": "unsafe"},
                    {"url": "https://images.example.org/photo.jpg", "alt": "Gallery overview"},
                ] + [{"url": f"https://images.example.org/{n}.jpg", "alt": "A" * 900}
                     for n in range(50)]
            }}],
        })

    tool = ExaContentsTool(ExaContentsClient(
        "test-key", allowed_domains=("*",), transport=httpx.MockTransport(handler)
    ))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    ordinary = await tool.execute({"url": target}, context)
    assert "extras" not in requests[-1]
    assert ordinary["image_links"] == []
    visual = await tool.execute({"url": target, "include_images": True}, context)
    assert requests[-1] == {
        "urls": [target], "highlights": True, "extras": {"richImageLinks": 40}
    }
    assert visual["image_links"][0] == {
        "url": "https://images.example.org/photo.jpg", "alt": "Gallery overview"
    }
    assert len(visual["image_links"]) == 39
    assert len(visual["image_links"][-1]["alt"]) == 500
