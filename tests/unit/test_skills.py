from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.instructions import InstructionAssembler
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, RunState, ToolCall
from my_agent.skills.catalog import MAX_SKILL_BYTES, discover_skills
from my_agent.tools.builtin.skills import ListSkillsTool, ReadSkillTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError
from my_agent.tools.failures import PublicToolValueError
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


def write_skill(root: Path, name: str = "summarize", body: str = "BODY-V1") -> Path:
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {name}\ndescription: Summarize project changes.\n---\n{body}\n",
        encoding="utf-8",
    )
    return path


def context_for(workspace: Path) -> ToolExecutionContext:
    return ToolExecutionContext(
        run_id=uuid4(),
        workspace=workspace,
        skill_snapshot=discover_skills(workspace).event_payload(),
    )


def test_workspace_precedence_and_progressive_prompt(tmp_path: Path) -> None:
    user = tmp_path / "user"
    write_skill(user, body="GLOBAL-BODY")
    write_skill(user, "another", "ANOTHER-BODY")
    path = write_skill(tmp_path / ".agents" / "skills", body="PROJECT-BODY")
    snapshot = InstructionAssembler(skill_user_root=user).assemble(tmp_path, "User wins.")
    assert snapshot.skills is not None
    entries = snapshot.skills["skills"]
    assert [s["name"] for s in entries] == ["another", "summarize"]
    assert entries[1]["scope"] == "workspace"
    assert entries[1]["content"] == "PROJECT-BODY"
    assert entries[1]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert "Summarize project changes." in snapshot.text
    assert "PROJECT-BODY" not in snapshot.text
    assert "GLOBAL-BODY" not in snapshot.text
    assert "ANOTHER-BODY" not in snapshot.text
    assert snapshot.text.index("Available skills") < snapshot.text.index("User wins.")
    assert snapshot.event_payload()["skills"] == snapshot.skills


@pytest.mark.parametrize(
    "content",
    [
        "No header",
        "---\nname: summarize\n",
        "---\n[invalid\n---\nbody",
        "---\n- list\n---\nbody",
        "---\nname: other\ndescription: test\n---\nbody",
        "---\nname: summarize\ndescription: 1\n---\nbody",
        "---\nname: summarize\ndescription: test\n---\n  ",
        "---\nname: summarize\ndescription: !!python/object:os.system {}\n---\nbody",
    ],
)
def test_bad_skill_is_reported_without_blocking_healthy_skill(tmp_path: Path, content: str) -> None:
    root = tmp_path / ".agents" / "skills"
    path = write_skill(root)
    path.write_text(content, encoding="utf-8")
    write_skill(root, "healthy")
    catalog = discover_skills(tmp_path)
    assert [s.name for s in catalog.skills] == ["healthy"]
    assert len(catalog.diagnostics) == 1
    assert "summarize" in catalog.diagnostics[0]


def test_utf8_bom_multiline_yaml_and_extra_metadata(tmp_path: Path) -> None:
    path = write_skill(tmp_path / ".agents" / "skills")
    path.write_text(
        "---\nname: summarize\ndescription: >-\n  First line\n  second line\n"
        "metadata:\n  author: demo\n---\n正文\n",
        encoding="utf-8-sig",
    )
    (skill,) = discover_skills(tmp_path).skills
    assert skill.description == "First line second line"
    assert skill.content == "正文"


@pytest.mark.parametrize(
    "raw", [b"\xff", b"x" * (MAX_SKILL_BYTES + 1)], ids=["invalid-utf8", "over-limit"]
)
def test_invalid_encoding_and_oversized_skill_are_diagnostics(tmp_path: Path, raw: bytes) -> None:
    write_skill(tmp_path / ".agents" / "skills").write_bytes(raw)
    catalog = discover_skills(tmp_path)
    assert not catalog.skills
    assert len(catalog.diagnostics) == 1


def test_discovery_is_shallow_and_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("my_agent.skills.catalog.MAX_SKILLS", 2)
    root = tmp_path / ".agents" / "skills"
    for name in ["alpha", "beta", "gamma"]:
        write_skill(root, name)
    write_skill(root / "nested", "hidden")
    catalog = discover_skills(tmp_path)
    assert [s.name for s in catalog.skills] == ["alpha", "beta"]
    assert "limit" in " ".join(catalog.diagnostics)


def test_body_budget_and_disabled_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_skill(tmp_path / ".agents" / "skills")
    monkeypatch.setattr("my_agent.skills.catalog.MAX_SNAPSHOT_BYTES", 1)
    catalog = discover_skills(tmp_path)
    assert not catalog.skills
    assert "2 MiB" in catalog.diagnostics[0]
    snapshot = InstructionAssembler(skills_enabled=False).assemble(tmp_path)
    assert "skills" not in snapshot.event_payload()
    assert "skill_read" not in snapshot.text


async def test_reads_frozen_body_and_live_reference_with_hash(tmp_path: Path) -> None:
    path = write_skill(tmp_path / ".agents" / "skills")
    reference = path.parent / "references" / "guide.md"
    reference.parent.mkdir()
    reference.write_text("REFERENCE", encoding="utf-8")
    context = context_for(tmp_path)
    write_skill(tmp_path / ".agents" / "skills", body="BODY-V2")
    tool = ReadSkillTool()
    body = await tool.execute({"name": "summarize"}, context)
    assert body["content"] == "BODY-V1"
    assert body["snapshot"] is True
    assert (await tool.execute({"name": "summarize", "path": "./SKILL.md"}, context))[
        "content"
    ] == "BODY-V1"
    if os.name == "nt":
        assert (await tool.execute({"name": "summarize", "path": "skill.md"}, context))[
            "content"
        ] == "BODY-V1"
    resource = await tool.execute({"name": "summarize", "path": "references/guide.md"}, context)
    assert resource["content"] == "REFERENCE"
    assert resource["sha256"] == hashlib.sha256(reference.read_bytes()).hexdigest()
    assert resource["snapshot"] is False
    listing = await ListSkillsTool().execute({}, context)
    assert "content" not in listing["skills"][0]
    path.unlink()
    assert (await tool.execute({"name": "summarize"}, context))["content"] == "BODY-V1"


@pytest.mark.parametrize(
    "path",
    [
        "../secret.txt",
        "references/../../secret.txt",
        "/etc/passwd",
        "C:\\secret.txt",
        "C:secret.txt",
        "\\\\host\\share\\file",
        ".env",
        ".ssh/id_rsa",
        "credentials.json",
    ],
)
async def test_resource_path_guards(tmp_path: Path, path: str) -> None:
    write_skill(tmp_path / ".agents" / "skills")
    with pytest.raises(PublicToolValueError, match="skill_resource_rejected"):
        await ReadSkillTool().execute({"name": "summarize", "path": path}, context_for(tmp_path))


async def test_missing_skill_has_safe_actionable_executor_feedback(tmp_path: Path) -> None:
    registry = ToolRegistry([ReadSkillTool()])
    call = ToolCall(call_id="missing", name="skill_read", arguments={"name": "SECRET-MARKER"})
    with pytest.raises(ToolExecutionError) as error:
        await DefaultToolExecutor(registry).execute(call, context_for(tmp_path))
    assert "skill_unavailable" in error.value.public_summary
    assert "skill_list" in error.value.public_summary
    assert "SECRET-MARKER" not in error.value.public_summary


def symlink(link: Path, target: Path, *, directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {type(error).__name__}")


async def test_resource_symlink_escape_is_rejected(tmp_path: Path) -> None:
    path = write_skill(tmp_path / ".agents" / "skills")
    context = context_for(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("PRIVATE", encoding="utf-8")
    symlink(path.parent / "escape.md", outside)
    with pytest.raises(PublicToolValueError, match="skill_resource_rejected"):
        await ReadSkillTool().execute({"name": "summarize", "path": "escape.md"}, context)


def test_symlinked_skill_outside_catalog_root_is_skipped(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    write_skill(outside)
    root = tmp_path / ".agents" / "skills"
    root.mkdir(parents=True)
    symlink(root / "summarize", outside / "summarize", directory=True)
    catalog = discover_skills(tmp_path)
    assert not catalog.skills
    assert "escapes" in catalog.diagnostics[0]


async def test_large_resource_is_not_silently_truncated(tmp_path: Path) -> None:
    path = write_skill(tmp_path / ".agents" / "skills")
    (path.parent / "large.txt").write_bytes(b"x" * (MAX_SKILL_BYTES + 1))
    with pytest.raises(PublicToolValueError, match="skill_resource_rejected"):
        await ReadSkillTool().execute(
            {"name": "summarize", "path": "large.txt"}, context_for(tmp_path)
        )


def test_cli_lists_and_inspects_without_initializing_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from my_agent.apps import cli

    write_skill(tmp_path / ".agents" / "skills")
    monkeypatch.setattr("my_agent.composition.user_config.system_home", lambda: tmp_path / "user")
    monkeypatch.setattr(
        cli, "build_container", lambda *_: pytest.fail("Unexpected runtime startup")
    )
    runner = CliRunner()
    result = runner.invoke(cli.app, ["skills", "--workspace", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "summarize (workspace)" in result.output
    assert "BODY-V1" not in result.output
    result = runner.invoke(cli.app, ["skills", "summarize", "--workspace", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "BODY-V1" in result.output
    result = runner.invoke(cli.app, ["skills", "absent", "--workspace", str(tmp_path)])
    assert result.exit_code == 1


async def test_skill_results_use_normal_result_paging(tmp_path: Path) -> None:
    write_skill(tmp_path / ".agents" / "skills", body="instruction " * 4000)
    context = context_for(tmp_path)
    registry = ToolRegistry([ReadSkillTool()])
    output = await DefaultToolExecutor(registry).execute(
        ToolCall(call_id="read", name="skill_read", arguments={"name": "summarize"}),
        context,
    )
    assert json.loads(output)["content"].startswith("instruction ")
    state = RunState(
        run_id=context.run_id, items=[ModelInputItem.tool_result("read", "skill_read", output)]
    )
    # A smaller public delivery budget must keep the normal event-recovery cursor.
    spec = registry.specs()[0].model_copy(update={"max_result_bytes": 2048})
    request = DefaultContextBuilder().build(state, [spec])
    delivered = decode_tool_result(request.items[0].content or "")
    assert delivered["delivery_status"] == "partial"
    assert delivered["next_cursor"]
    assert delivered["result_ref"] == f"tool-event://{context.run_id}/read"
    assert state.items[0].content == output
