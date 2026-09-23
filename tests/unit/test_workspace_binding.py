from pathlib import Path

import pytest

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings


@pytest.mark.asyncio
async def test_shared_database_resume_scope_follows_the_current_workspace(tmp_path: Path) -> None:
    database = tmp_path / "events.db"
    url = f"sqlite+aiosqlite:///{database.as_posix()}"
    workspace_a = tmp_path / "alpha"
    workspace_b = tmp_path / "beta"
    workspace_a.mkdir()
    workspace_b.mkdir()

    first = await build_container(
        Settings(
            provider="demo",
            workspace=workspace_a,
            database_url=url,
            compaction_enabled=False,
        )
    )
    try:
        started = await first.service.start("hello from alpha", model="demo", instructions="safe")
        conversation_id = started.state.conversation_id or started.state.run_id
        assert len(await first.service.list_conversations(workspace=workspace_a)) == 1
        assert await first.service.list_conversations(workspace=workspace_b) == []
        assert len(await first.service.list_conversations()) == 1
        assert started.state.workspace_root == str(workspace_a.resolve())
        assert started.state.workspace_key
        assert "alpha" not in started.state.workspace_key
    finally:
        await first.close()

    second = await build_container(
        Settings(
            provider="demo",
            workspace=workspace_b,
            database_url=url,
            compaction_enabled=False,
        )
    )
    try:
        with pytest.raises(ValueError, match="different workspace"):
            await second.service.follow_up(
                conversation_id,
                "continue in another workspace",
                model="demo",
                instructions="safe",
            )
    finally:
        await second.close()
