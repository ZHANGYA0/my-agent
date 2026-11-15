from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.builtin.download import WebDownloadTool
from my_agent.tools.builtin.web import WebFetchTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


@pytest.mark.asyncio
@pytest.mark.parametrize("long_body", [False, True])
async def test_capture_completeness_is_not_dataset_completeness(
    tmp_path: Path,
    long_body: bool,
) -> None:
    # Simulated API's name says All, but the response itself supplies no scope proof.
    body = json.dumps({"rows": ["untrusted data " * (5000 if long_body else 1)] * 3})
    client = HttpxWebClient(
        allow_private_networks=True,
        allowed_domains=("test.local",),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                content=body.encode(),
                headers={"content-type": "application/json"},
            )
        ),
    )
    executor = DefaultToolExecutor(
        ToolRegistry([WebFetchTool(client)]),
        result_store=LocalToolResultStore(tmp_path),
    )
    result = decode_tool_result(
        await executor.execute(
            ToolCall(
                call_id="read",
                name="web_fetch",
                arguments={
                    "url": "https://test.local/GetAll",
                    "max_bytes": 1000000,
                },
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    )
    assert result["source_coverage"] == "not_verified_by_tool"
    assert "saved response only" in result["coverage_guidance"]
    assert "not additional source pages" in result["coverage_guidance"]
    assert "README" not in result["coverage_guidance"]
    if long_body:
        assert result["body"] == body and result["truncated"] is False
        result = decode_tool_result(
            project_tool_result(
                ModelInputItem.tool_result("read", "web_fetch", json.dumps(result)),
                uuid4(),
                WebFetchTool(client).spec,
            ).content
            or "{}"
        )
        assert result["delivery_status"] == "partial"
        assert result["source_truncated"] is False
        assert result["recoverable"] is True
        assert result["result_ref"]
    else:
        assert result["body"] == body
        assert result["truncated"] is False


@pytest.mark.asyncio
async def test_download_keeps_bytes_and_does_not_claim_collection_coverage(tmp_path: Path) -> None:
    raw = b'{"rows":[1,2,3]}'
    client = HttpxWebClient(
        allow_private_networks=True,
        allowed_domains=("test.local",),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                content=raw,
                headers={"content-type": "application/json"},
            )
        ),
    )
    result = await WebDownloadTool(client).execute(
        {"url": "https://test.local/GetAll", "path": "records.json"},
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert (tmp_path / "records.json").read_bytes() == raw
    assert result["source_coverage"] == "not_verified_by_tool"
    assert "saved response only" in result["coverage_guidance"]
