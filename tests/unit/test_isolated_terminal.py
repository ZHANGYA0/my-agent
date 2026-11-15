"""The remote environment port must not leak host tools or execute locally."""

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from jsonschema import ValidationError, validate

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.models import RiskLevel, ToolCall
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.policy.protocol import PolicyOutcome
from my_agent.tools.builtin.remote_terminal import RemoteTerminalTool
from my_agent.tools.protocol import ToolExecutionContext


@pytest.mark.asyncio
async def test_terminal_delegates_exact_command_and_full_result(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    large = "x" * 100_000

    async def remote(request: dict[str, Any]) -> dict[str, Any]:
        calls.append(request)
        return {"stdout": large, "stderr": "", "exit_code": 0}

    tool = RemoteTerminalTool(remote)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    result = await tool.execute({"command": "printf test", "cwd": "/app"}, context)
    assert result["stdout"] == large
    assert calls[0]["cwd"] == "/app"
    assert calls[0]["command"] == "printf test"
    assert calls[0]["run_id"] == str(context.run_id)
    assert calls[0]["timeout_seconds"] == 120
    assert not await asyncio.to_thread(lambda: list(tmp_path.iterdir()))


@pytest.mark.parametrize(
    "arguments",
    [
        {"command": "id", "env": {"API_KEY": "not-allowed"}},
        {"command": "id", "timeout_seconds": 601},
        {"command": "id", "cwd": "C:/host"},
        {"command": ""},
    ],
)
def test_terminal_rejects_environment_overrides(arguments: dict[str, Any]) -> None:
    async def remote(_: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("Validation must not execute")

    with pytest.raises(ValidationError):
        validate(arguments, RemoteTerminalTool(remote).spec.input_schema)


@pytest.mark.asyncio
async def test_terminal_keeps_command_approval_boundary(tmp_path: Path) -> None:
    async def remote(_: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("Policy must not execute")

    tool = RemoteTerminalTool(remote)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    decision = await DefaultPolicyEngine().evaluate(
        tool.spec,
        ToolCall(call_id="call-1", name="terminal_exec", arguments={"command": "id"}),
        context,
    )
    assert tool.spec.risk_level == RiskLevel.R2_EXTERNAL_OR_COMMAND
    assert tool.spec.retry.max_attempts == 1
    assert decision.outcome == PolicyOutcome.REQUIRE_APPROVAL


@pytest.mark.asyncio
async def test_isolated_profile_replaces_all_default_host_tools(tmp_path: Path) -> None:
    async def remote(_: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("Building the container must not execute")

    components = await build_container(
        Settings(
            provider="demo",
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{tmp_path.as_posix()}/events.db",
            mcp_servers=[],
            model_routes=[],
        ),
        isolated_tools=[RemoteTerminalTool(remote)],
    )
    try:
        names = {spec.name for spec in components.runtime.tool_specs}
        assert names == {"terminal_exec", "tool_result_read", "tool_result_search"}
    finally:
        await components.close()
