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


@pytest.mark.asyncio
async def test_composition_keeps_browser_render_with_wsl_command_sandbox(tmp_path: Path) -> None:
    container = await build_container(
        Settings(
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'events.db'}",
            sandbox_backend="wsl_bubblewrap",
            browser_executable="browser-test",
        )
    )
    try:
        specs = {spec.name: spec for spec in container.runtime.tool_specs}
        assert "browser_render" in specs
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_composition_registers_ddgs_bing_search(tmp_path: Path) -> None:
    container = await build_container(
        Settings(
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'events.db'}",
            web_search_backend="ddgs_bing",
            network_allowed_domains=["www.bing.com"],
        )
    )
    try:
        specs = {spec.name: spec for spec in container.runtime.tool_specs}
        assert "web_search" in specs
        assert specs["web_search"].resource_scopes == ["network:http:read"]
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_composition_registers_exa_search_from_key(tmp_path: Path) -> None:
    container = await build_container(
        Settings(
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'events.db'}",
            exa_api_key="test-secret",
            network_allowed_domains=["api.exa.ai"],
        )
    )
    try:
        specs = {spec.name: spec for spec in container.runtime.tool_specs}
        assert "web_search" in specs
        assert specs["web_search"].resource_scopes == ["network:http:read"]
    finally:
        await container.close()


@pytest.mark.parametrize("backend", ["exa", "ddgs_bing"])
async def test_unrestricted_network_configuration_reaches_all_adapters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
) -> None:
    from my_agent.composition import bootstrap

    names = [
        "HttpxWebClient",
        "ArquivoSearchClient",
        "CdpChromiumBrowser",
        "SandboxedChromiumInteraction",
    ]
    names += (
        ["ExaSearchClient", "ExaContentsClient"] if backend == "exa" else ["DdgsBingSearchClient"]
    )
    seen: dict[str, dict[str, object]] = {}

    def wrap(name: str):
        original = getattr(bootstrap, name)

        def create(*args: object, **kwargs: object):
            seen[name] = kwargs
            return original(*args, **kwargs)

        return create

    for name in names:
        monkeypatch.setattr(bootstrap, name, wrap(name))
    container = await build_container(
        Settings(
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{tmp_path / 'events.db'}",
            browser_executable="browser-test",
            browser_automation_runtime="node-test",
            web_search_backend=backend,
            exa_api_key="test-key" if backend == "exa" else None,
            network_allowed_domains=["*"],
            allow_private_network_tools=True,
        )
    )
    try:
        assert set(seen) == set(names)
        for name, arguments in seen.items():
            assert arguments["allow_private_networks"] is True, name
            assert arguments["allowed_domains"] == ("*",), name
    finally:
        await container.close()
