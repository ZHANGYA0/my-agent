from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.domain.models import ToolCall
from my_agent.tools.adapters.browser_sessions import BrowserSessions, session_lock
from my_agent.tools.builtin.browser import BrowserRenderTool
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.executor import DefaultToolExecutor, ToolArgumentsError
from my_agent.tools.failures import PublicToolError
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


@pytest.mark.asyncio
async def test_os_lock_blocks_and_releases(tmp_path: Path) -> None:
    lock = tmp_path / "session.lock"
    async with session_lock(lock):
        with pytest.raises(TimeoutError, match="busy"):
            async with session_lock(lock, timeout_seconds=0.03):
                pytest.fail("Concurrent lease acquired")
    async with session_lock(lock, timeout_seconds=0.03):
        pass


@pytest.mark.asyncio
async def test_unknown_page_does_not_launch_browser(tmp_path: Path) -> None:
    sessions = BrowserSessions("DO-NOT-LAUNCH", allowed_domains=("*",))
    with pytest.raises(ValueError, match="Unknown page_id") as failure:
        async with sessions.lease(
            ToolExecutionContext(workspace=tmp_path, run_id=uuid4()), page_id=str(uuid4())
        ):
            pytest.fail("Unknown page accepted")
    assert isinstance(failure.value, PublicToolError)
    assert failure.value.source_response is not None
    assert "Unknown page_id" in failure.value.source_response.excerpt


@pytest.mark.parametrize("tool_name", ["browser_render", "browser_interact"])
@pytest.mark.parametrize("mode", ["missing", "both", "page", "url"])
def test_tool_target_schema_is_unambiguous(tool_name: str, mode: str) -> None:
    # Validation must reject ambiguous targets before any browser or policy runs.
    reader = BrowserRenderTool(None)  # type: ignore[arg-type]
    actor = BrowserInteractTool(None)  # type: ignore[arg-type]
    executor = DefaultToolExecutor(ToolRegistry([reader, actor]))
    arguments: dict[str, Any] = (
        {"steps": [{"action": "wait"}]} if tool_name == "browser_interact" else {}
    )
    if mode in {"both", "page"}:
        arguments["page_id"] = str(uuid4())
    if mode in {"both", "url"}:
        arguments["url"] = "https://example.org"
    call = ToolCall(call_id="validate", name=tool_name, arguments=arguments)
    if mode in {"both", "missing"}:
        with pytest.raises(ToolArgumentsError):
            executor.validate(call)
    else:
        executor.validate(call)


@pytest.mark.asyncio
async def test_lost_browser_does_not_leave_human_control_stuck(tmp_path: Path) -> None:
    sessions = BrowserSessions("DO-NOT-LAUNCH", allowed_domains=("*",))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    directory = sessions.directory(context)
    directory.mkdir(parents=True)
    page_id = str(uuid4())
    state = {
        "pages": {page_id: "lost-target"},
        "human_page": page_id,
        "policy": {"domains": ["*"], "private": False},
    }
    (directory / "session.json").write_text(json.dumps(state), "utf-8")
    await sessions.release_handoff(context, page_id)
    await sessions.release_handoff(context, page_id)  # crash-safe idempotent release
    state = json.loads((directory / "session.json").read_text("utf-8"))
    assert state["human_page"] is None
    with pytest.raises(ValueError, match="Browser/page was lost"):
        async with sessions.lease(context, page_id=page_id):
            pytest.fail("Lost page accepted")
