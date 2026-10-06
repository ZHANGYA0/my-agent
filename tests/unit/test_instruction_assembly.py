from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from my_agent.context.instructions import InstructionAssembler, InstructionLoadError


def test_instruction_layers_have_stable_order_and_auditable_sources(tmp_path: Path) -> None:
    global_file = tmp_path / "user" / "AGENTS.md"
    global_file.parent.mkdir()
    global_file.write_text("Prefer concise answers.", encoding="utf-8")
    workspace = tmp_path / "project"
    workspace.mkdir()
    project_file = workspace / "AGENTS.md"
    project_file.write_text("Run pytest before finishing.", encoding="utf-8")

    snapshot = InstructionAssembler(global_file=global_file).assemble(
        workspace, "Answer in Chinese."
    )

    assert [source.kind for source in snapshot.sources] == [
        "core", "global", "workspace", "run"
    ]
    assert snapshot.text.index("careful local Agent") < snapshot.text.index(
        "Prefer concise answers."
    ) < snapshot.text.index("Run pytest before finishing.") < snapshot.text.index(
        "Answer in Chinese."
    )
    assert snapshot.sources[0].version == "system-v1"
    assert snapshot.sources[1].path == str(global_file.resolve())
    assert snapshot.sources[2].path == str(project_file)
    assert snapshot.sources[2].sha256 == hashlib.sha256(project_file.read_bytes()).hexdigest()
    assert snapshot.sha256 == hashlib.sha256(snapshot.text.encode("utf-8")).hexdigest()


def test_instruction_files_are_optional_and_reloaded_for_new_snapshot(tmp_path: Path) -> None:
    assembler = InstructionAssembler(global_file=tmp_path / "missing" / "AGENTS.md")
    first = assembler.assemble(tmp_path)
    assert [source.kind for source in first.sources] == ["core"]
    (tmp_path / "AGENTS.md").write_text("Project version one", encoding="utf-8")
    second = assembler.assemble(tmp_path)
    assert "Project version one" in second.text
    assert "Project version one" not in first.text
    assert first.sha256 != second.sha256


def test_oversized_invalid_or_escaping_workspace_file_is_rejected(tmp_path: Path) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    project_file = workspace / "AGENTS.md"
    assembler = InstructionAssembler()
    project_file.write_bytes(b"x" * (64 * 1024 + 1))
    with pytest.raises(InstructionLoadError, match="64 KiB"):
        assembler.assemble(workspace)
    project_file.write_bytes(b"\xff")
    with pytest.raises(InstructionLoadError, match="UTF-8"):
        assembler.assemble(workspace)
    project_file.unlink()
    outside = tmp_path / "outside.md"
    outside.write_text("not in workspace", encoding="utf-8")
    try:
        project_file.symlink_to(outside)
    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {type(error).__name__}")
    with pytest.raises(InstructionLoadError, match="escapes"):
        assembler.assemble(workspace)
