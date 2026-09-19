from __future__ import annotations

from pathlib import Path

import pytest

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings


@pytest.mark.asyncio
async def test_composition_registers_configured_external_tools(tmp_path: Path) -> None:
    container = await build_container(
        Settings(
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'events.db'}",
            browser_executable="browser-test",
            browser_automation_runtime="node-test",
            web_search_endpoint="https://search.example/search",
            mcp_servers=[{"name": "fixture", "executable": "server-test"}],
        )
    )
    try:
        specs = {spec.name: spec for spec in container.runtime.tool_specs}
        assert {
            "web_fetch",
            "web_download",
            "web_search",
            "browser_render",
            "browser_interact",
            "mcp_list_tools",
            "mcp_call",
        } <= specs.keys()
        assert specs["mcp_call"].input_schema["properties"]["server"]["enum"] == ["fixture"]
    finally:
        await container.close()
