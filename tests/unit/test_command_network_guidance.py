from pathlib import Path

import pytest

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.tools.builtin.command import RunCommandTool, RunHighRiskCommandTool


@pytest.mark.parametrize("tool_class", [RunCommandTool, RunHighRiskCommandTool])
def test_command_hints_do_not_change_approval_or_network_boundary(
    tmp_path: Path,
    tool_class: type[RunCommandTool] | type[RunHighRiskCommandTool],
) -> None:
    sandbox = LocalProcessSandbox(tmp_path)
    default = tool_class(sandbox).spec
    isolated = tool_class(sandbox, network_access="disabled").spec
    assert "no network access" in isolated.description
    assert "web_fetch/web_download" in isolated.description
    assert "exit code 0 alone" not in isolated.description
    assert "no network access" not in default.description
    assert "not guaranteed" in default.description
    assert isolated.risk_level == default.risk_level
    assert isolated.resource_scopes == default.resource_scopes
    assert isolated.input_schema == default.input_schema


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["local", "container", "wsl_bubblewrap"])
async def test_bootstrap_declares_actual_command_network_capability(
    tmp_path: Path,
    backend: str,
) -> None:
    components = await build_container(
        Settings(
            provider="demo",
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
            sandbox_backend=backend,
            exa_api_key=None,
        )
    )
    try:
        specs = {s.name: s for s in components.runtime.tool_specs}
        for name in ("run_command", "run_high_risk_command"):
            assert ("no network access" in specs[name].description) == (backend != "local")
    finally:
        await components.close()
