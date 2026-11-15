from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from jsonschema import ValidationError, validate

from my_agent.tools.builtin.search import WebSearchTool, search_query
from my_agent.tools.external_protocol import WebSearchResult
from my_agent.tools.protocol import ToolExecutionContext


class _SearchClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def search(self, query: str, *, max_results: int, **kwargs: object) -> WebSearchResult:
        del kwargs
        self.calls.append((query, max_results))
        return WebSearchResult(query=query, results=[])


@pytest.mark.asyncio
async def test_work_discovery_uses_only_identity_and_preserves_existing_query_mode(
    tmp_path: Path,
) -> None:
    client = _SearchClient()
    tool = WebSearchTool(client)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    for arguments in (
        {"work_title": "River Sensor Handbook", "work_author": "Field Group"},
        {"query": "  exact free query  "},
        {"work_title": "Anonymous report"},
    ):
        validate(arguments, tool.spec.input_schema)
        await tool.execute(arguments, context)
    assert client.calls == [
        ("River Sensor Handbook Field Group", 10),
        ("  exact free query  ", 5),
        ("Anonymous report", 10),
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"work_author": "Creator"},
        {"query": "x", "work_title": "Title"},
        {"query": "x", "work_author": "Creator"},
        {"work_title": ""},
        {"work_title": "Title", "work_author": ""},
        {"work_title": "x" * 301},
    ],
)
def test_discovery_rejects_mixed_or_invalid_inputs(arguments: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        validate(arguments, WebSearchTool(_SearchClient()).spec.input_schema)


@pytest.mark.parametrize("arguments", [{"query": " "}, {"work_title": " "}])
def test_whitespace_only_identity_is_not_sent_to_search(arguments: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        search_query(arguments)
