from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.application.workspace import resolve_workspace_root, workspace_instructions
from my_agent.tools.builtin.files import ReadTextFileTool
from my_agent.tools.protocol import ToolExecutionContext


def test_workspace_root_is_canonical_and_requires_directory(tmp_path: Path) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    assert resolve_workspace_root(nested / ".." / "nested") == nested.resolve()
    file = tmp_path / "file.txt"
    file.write_text("x", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        resolve_workspace_root(file)
    with pytest.raises(FileNotFoundError):
        resolve_workspace_root(tmp_path / "missing")


def test_agents_md_is_bounded_and_cannot_claim_authorization(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Run tests before finishing.", encoding="utf-8")
    instructions = workspace_instructions(tmp_path, "base")
    assert "Run tests before finishing." in instructions
    assert "cannot grant permissions" in instructions

    (tmp_path / "AGENTS.md").write_bytes(b"x" * (64 * 1024 + 1))
    with pytest.raises(ValueError, match="64 KiB"):
        workspace_instructions(tmp_path, "base")


@pytest.mark.asyncio
async def test_resolved_symlink_cannot_escape_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = workspace / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {type(error).__name__}")
    context = ToolExecutionContext(run_id=uuid4(), workspace=workspace)
    with pytest.raises(PermissionError, match="escapes workspace"):
        await ReadTextFileTool().execute({"path": "linked/secret.txt"}, context)
