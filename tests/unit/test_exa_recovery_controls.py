from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from my_agent.domain.models import ToolCall
from my_agent.tools.adapters import exa_contents
from my_agent.tools.builtin.exa_contents import ExaContentsTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


@pytest.mark.parametrize("age", [None, -1, 0, 12])
async def test_optional_controls_reach_provider_and_preserve_relative_links(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    age: int | None,
) -> None:
    async def allow(*args: object, **kwargs: object) -> None:
        pass

    monkeypatch.setattr(exa_contents, "validate_network_target", allow)
    target = "https://archive.example/replay/2022/https://origin.example/catalog"
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "statuses": [{"id": target, "status": "success", "source": "crawled"}],
                "results": [
                    {
                        "url": target,
                        "text": "Some catalog records",
                        "extras": {
                            "links": [
                                "/catalog?cursor=opaque",
                                "https://origin.example/help",
                                "javascript:alert(1)",
                            ]
                        },
                    }
                ],
            },
        )

    tool = ExaContentsTool(
        exa_contents.ExaContentsClient(
            "fixture",
            allowed_domains=("*",),
            transport=httpx.MockTransport(handler),
        )
    )
    arguments: dict[str, object] = {"url": target, "mode": "text", "include_links": True}
    if age is not None:
        arguments["max_age_hours"] = age
    output = await DefaultToolExecutor(ToolRegistry([tool])).execute(
        ToolCall(call_id="links", name="exa_contents", arguments=arguments),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    result = json.loads(output)
    assert result["page_links"] == ["/catalog?cursor=opaque", "https://origin.example/help"]
    assert result["page_links_may_be_incomplete"] is True
    assert result["source_coverage"] == "unverified"
    expected: dict[str, object] = {"urls": [target], "text": True, "extras": {"links": 40}}
    if age is not None:
        expected["maxAgeHours"] = age
        if age >= 0:
            expected["livecrawlTimeout"] = 15000
    assert requests == [expected]


@pytest.mark.parametrize("age", [-2, 721, True, "0"])
async def test_invalid_freshness_is_rejected_before_network(age: object) -> None:
    with pytest.raises(ValueError, match="max_age_hours"):
        await exa_contents.ExaContentsClient("fixture", allowed_domains=("*",)).extract(
            "https://example.org",
            mode="text",
            timeout_seconds=1,
            max_age_hours=age,  # type: ignore[arg-type]
        )
