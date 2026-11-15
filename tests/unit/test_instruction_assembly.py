from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta, timezone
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
        "core",
        "global",
        "workspace",
        "run",
        "runtime",
    ]
    assert (
        snapshot.text.index("careful local Agent")
        < snapshot.text.index("Prefer concise answers.")
        < snapshot.text.index("Run pytest before finishing.")
        < snapshot.text.index("Answer in Chinese.")
    )
    assert snapshot.sources[0].version == "system-v23"
    assert snapshot.sources[1].path == str(global_file.resolve())
    assert snapshot.sources[2].path == str(project_file)
    assert snapshot.sources[2].sha256 == hashlib.sha256(project_file.read_bytes()).hexdigest()
    assert snapshot.sha256 == hashlib.sha256(snapshot.text.encode("utf-8")).hexdigest()


def test_core_does_not_special_case_quoted_word_matching(tmp_path: Path) -> None:
    text = InstructionAssembler().assemble(tmp_path).text
    assert "If the user quotes a word to match" not in text
    assert "Preserve the user's active requirements" in text
    assert "For a lossless transformation" in text
    assert "check for omitted or duplicated items" in text
    assert "definitions, selection criteria, and requested output" in text


def test_instruction_files_are_optional_and_reloaded_for_new_snapshot(tmp_path: Path) -> None:
    assembler = InstructionAssembler(global_file=tmp_path / "missing" / "AGENTS.md")
    first = assembler.assemble(tmp_path)
    assert [source.kind for source in first.sources] == ["core", "runtime"]
    (tmp_path / "AGENTS.md").write_text("Project version one", encoding="utf-8")
    second = assembler.assemble(tmp_path)
    assert "Project version one" in second.text
    assert "Project version one" not in first.text
    assert first.sha256 != second.sha256


def test_runtime_date_refreshes_without_modifying_core_and_is_stable_within_day(
    tmp_path: Path,
) -> None:
    zone = timezone(timedelta(hours=8), "Asia/Shanghai")
    clock = [datetime(2031, 12, 31, 23, 58, tzinfo=zone)]
    assembler = InstructionAssembler(now=lambda: clock[0])
    first = assembler.assemble(tmp_path)
    assert "Current date: 2031-12-31" in first.text
    assert "Timezone: Asia/Shanghai (UTC+08:00)" in first.text
    assert "23:58" not in first.text
    clock[0] += timedelta(minutes=1)
    assert assembler.assemble(tmp_path) == first
    clock[0] += timedelta(minutes=2)
    next_day = assembler.assemble(tmp_path)
    assert "Current date: 2032-01-01" in next_day.text
    assert next_day.sources[0] == first.sources[0]
    assert next_day.sha256 != first.sha256
    source = first.sources[-1]
    runtime_text = first.text[first.text.index("Runtime context (captured") :]
    assert source.version == "runtime-date-v1" and source.path is None
    assert source.sha256 == hashlib.sha256(runtime_text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    "hours,minutes,expected", [(0, 0, "+00:00"), (-3, -30, "-03:30"), (5, 45, "+05:45")]
)
def test_runtime_date_uses_clock_local_day_and_offset(
    tmp_path: Path,
    hours: int,
    minutes: int,
    expected: str,
) -> None:
    zone = timezone(timedelta(hours=hours, minutes=minutes))
    instant = datetime(2033, 1, 1, 1, tzinfo=UTC).astimezone(zone)
    snapshot = InstructionAssembler(now=lambda: instant).assemble(tmp_path)
    assert f"Current date: {instant.date().isoformat()}" in snapshot.text
    assert f"(UTC{expected})" in snapshot.text


def test_runtime_date_rejects_naive_clock(tmp_path: Path) -> None:
    with pytest.raises(InstructionLoadError, match="timezone-aware"):
        InstructionAssembler(now=lambda: datetime(2030, 1, 1)).assemble(tmp_path)


def test_temporal_coverage_rule_is_generic_and_preserves_explicit_cutoff(tmp_path: Path) -> None:
    text = InstructionAssembler().assemble(tmp_path).text
    assert "honor explicit cutoffs or runtime date" in text
    assert "First/earliest claims need a complete relevant ordered prefix" in text
    assert "an equivalent reliable aggregate" in text
    assert "An empty page or window EOF is not global absence" in text
    assert "counts and rankings need sufficient coverage" in text
    assert "If coverage is incomplete, report what is missing" in text
    section = text.split("For range/paged queries,", 1)[1].split("\n\n", 1)[0]
    assert all(value not in section for value in ["Apple", "AAPL", "2018", "28", "Yahoo"])


def test_formatted_document_image_verification_is_a_core_rule(tmp_path: Path) -> None:
    snapshot = InstructionAssembler().assemble(tmp_path)
    assert "For formatted documents, including PDF, Word, spreadsheets, and presentations" in (
        snapshot.text
    )
    assert "first use text search and extraction for screening" in snapshot.text
    assert "actively choose the relevant source pages or regions" in snapshot.text
    assert "not the default text reader" in snapshot.text
    assert "explicitly report the uncertainty" in snapshot.text
    assert "mandatory even when extracted text appears readable" not in snapshot.text
    assert "Viewing an image does not by itself verify its transcription" in snapshot.text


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
