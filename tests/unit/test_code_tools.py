from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.tools.builtin.git import InspectGitChangesTool
from my_agent.tools.builtin.workspace import ListWorkspaceFilesTool, SearchWorkspaceTextTool
from my_agent.tools.protocol import ToolExecutionContext


@pytest.mark.asyncio
async def test_workspace_list_and_search_are_bounded_and_ignore_generated_trees(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "alpha.py").write_text("def Alpha():\n    return 42\n", encoding="utf-8")
    (tmp_path / "src" / "beta.py").write_text("value = 'alpha'\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("Alpha notes\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("ignored.txt\nignored-dir/\n", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("Alpha ignored\n", encoding="utf-8")
    (tmp_path / "ignored-dir").mkdir()
    (tmp_path / "ignored-dir" / "hidden.txt").write_text("Alpha ignored\n", encoding="utf-8")
    (tmp_path / ".env").write_text("TOKEN=do-not-read\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "secret.txt").write_text("Alpha hidden\n", encoding="utf-8")
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    listing = await ListWorkspaceFilesTool().execute(
        {"path": ".", "pattern": "*.py", "max_results": 1}, context
    )
    search = await SearchWorkspaceTextTool().execute(
        {"query": "alpha", "case_sensitive": False, "max_results": 10}, context
    )

    assert listing == {
        "path": ".",
        "files": [
            {"path": "src/alpha.py", "bytes": (tmp_path / "src" / "alpha.py").stat().st_size}
        ],
        "truncated": True,
    }
    assert {item["path"] for item in search["matches"]} == {
        "notes.md",
        "src/alpha.py",
        "src/beta.py",
    }
    assert not any(str(item["path"]).startswith(".git/") for item in search["matches"])
    assert not any("ignored" in str(item["path"]) for item in search["matches"])
    assert not any(str(item["path"]) == ".env" for item in search["matches"])

    with pytest.raises(PermissionError):
        await ListWorkspaceFilesTool().execute({"path": "../outside"}, context)


@pytest.mark.skipif(shutil.which("git") is None, reason="git executable is unavailable")
@pytest.mark.asyncio
async def test_git_change_inspection_is_read_only_and_includes_untracked_diff(
    tmp_path: Path,
) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "phase2@example.invalid")
    _git(tmp_path, "config", "user.name", "Phase 2 Test")
    tracked = tmp_path / "calculator.py"
    tracked.write_text("def total(values):\n    return sum(values) + 1\n", encoding="utf-8")
    _git(tmp_path, "add", "calculator.py")
    _git(tmp_path, "commit", "-m", "initial")
    tracked.write_text("def total(values):\n    return sum(values)\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("verified\n", encoding="utf-8")
    before = _git(tmp_path, "status", "--porcelain=v1")
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    result = await InspectGitChangesTool(LocalProcessSandbox(tmp_path)).execute({}, context)

    assert _git(tmp_path, "status", "--porcelain=v1") == before
    assert {item["code"] for item in result["status"]} == {" M", "??"}
    assert "-    return sum(values) + 1" in result["diff"]
    assert "+    return sum(values)" in result["diff"]
    assert "+++ b/notes.txt" in result["diff"]
    assert result["truncated"] is False

    with pytest.raises(ValueError, match="cannot start"):
        await InspectGitChangesTool(LocalProcessSandbox(tmp_path)).execute(
            {"paths": ["--cached"]}, context
        )
    with pytest.raises(PermissionError):
        await InspectGitChangesTool(LocalProcessSandbox(tmp_path)).execute(
            {"paths": ["../outside.py"]}, context
        )


def _git(workspace: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=workspace,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout
