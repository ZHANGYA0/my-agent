from __future__ import annotations

import sqlite3
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.prepare_terminal_bench import (
    CommandJournal,
    capture_startup_evidence,
    prepare,
    replay,
    source_snapshot,
    task_inventory,
)
from scripts.run_terminal_bench import linux_path


@pytest.mark.skipif(sys.platform != "linux", reason="native Linux path contract")
def test_linux_path_preserves_native_absolute_paths() -> None:
    assert linux_path(Path("/tmp/agent-native-evaluation")) == "/tmp/agent-native-evaluation"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-to-WSL path contract")
def test_linux_path_maps_windows_drive_and_preserves_spaces() -> None:
    assert linux_path(Path("C:/agent evaluation")) == "/mnt/c/agent evaluation"


def test_inventory_uses_config_not_reference_solution(tmp_path: Path) -> None:
    directory = tmp_path / "tasks" / "unrelated-example"
    directory.mkdir(parents=True)
    (directory / "task.toml").write_text(
        '[task]\nname="example/unrelated"\n[metadata]\ncategory="debugging"\n'
        "[agent]\ntimeout_sec=900\n[environment]\ngpus=0\n",
        encoding="utf-8",
    )
    (directory / "solution").mkdir()
    (directory / "solution" / "solve.sh").write_bytes(b"not included in metadata")
    row = task_inventory(tmp_path)[0]
    assert row["name"] == "example/unrelated" and row["agent_timeout_sec"] == 900
    assert "solution" not in str(row)


def test_snapshot_retains_sources_and_excludes_local_configuration(tmp_path: Path) -> None:
    for directory in ("src", "scripts"):
        (tmp_path / directory).mkdir()
    (tmp_path / "src" / "example.py").write_bytes(b"print('example')\n")
    (tmp_path / ".env").write_bytes(b"not source code")
    (tmp_path / "pyproject.toml").write_bytes(b"[project]\n")
    (tmp_path / "uv.lock").write_bytes(b"version=1\n")
    target = tmp_path / "snapshot"
    result = source_snapshot(tmp_path, target)
    assert result["consistent"] is True and result["files"] == 3
    assert not (target / ".env").exists()
    assert (target / "src" / "example.py").read_bytes() == b"print('example')\n"
    with pytest.raises(FileExistsError):
        source_snapshot(tmp_path, target)


def test_failed_commands_preserve_output_and_readonly_replay(tmp_path: Path, capsys) -> None:
    path = tmp_path / "commands.db"
    journal = CommandJournal(path)
    result = journal.run(
        "failure", [sys.executable, "-c", "import sys; print('visible'); sys.exit(7)"]
    )
    assert result["exit_code"] == 7 and result["stdout"].strip() == "visible"
    before = path.read_bytes()
    replay(path)
    assert "exit=7" in capsys.readouterr().out and path.read_bytes() == before
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT stdout FROM commands").fetchone()[0].strip() == b"visible"


def test_diagnostic_timeout_is_not_success(tmp_path: Path) -> None:
    journal = CommandJournal(tmp_path / "commands.db")
    result = journal.run(
        "bounded",
        [sys.executable, "-u", "-c", "import time; print('before wait'); time.sleep(10)"],
        timeout=0.5,
    )
    assert result["timed_out"] is True and result["exit_code"] is None
    assert "before wait" in result["stdout"]


def test_startup_excerpt_excludes_unrelated_lines_and_preserves_source(tmp_path: Path) -> None:
    source = tmp_path / "source.log"
    raw = (
        "unrelated account telemetry must not be copied\n"
        "starting services: initializing Ingest server: socket unavailable\n"
    )
    source.write_text(raw, encoding="utf-8")
    target = tmp_path / "excerpt.txt"
    record = capture_startup_evidence(source, target)
    assert record["matching_lines"] == 1
    assert "account telemetry" not in target.read_text(encoding="utf-8")
    assert source.read_text(encoding="utf-8") == raw


def test_unavailable_engine_is_not_a_zero_benchmark_score(tmp_path: Path, monkeypatch) -> None:
    directory = tmp_path / "dataset" / "tasks" / "unrelated"
    directory.mkdir(parents=True)
    (directory / "task.toml").write_text('[task]\nname="example/unrelated"\n', encoding="utf-8")
    for name in ("src", "scripts"):
        (tmp_path / name).mkdir()
    (tmp_path / "pyproject.toml").write_bytes(b"[project]\n")
    (tmp_path / "uv.lock").write_bytes(b"version=1\n")

    def recorded_probe(self, name, argv, *, timeout=20):
        del self, argv, timeout
        value = {"name": name, "exit_code": 0, "stdout": "", "stderr": ""}
        if name == "docker_engine":
            value.update(exit_code=1, stderr="engine unavailable")
        if name == "harbor_schema_validation":
            value["stdout"] = '{"harbor":"test-double","validated_tasks":1}'
        return value

    monkeypatch.setattr(CommandJournal, "run", recorded_probe)
    result = prepare(
        Namespace(
            project=tmp_path,
            dataset=directory.parents[1],
            output=tmp_path / "workspace/public-benchmarks/terminal-bench/run",
            distribution="unused",
            harbor_python="not-executed",
            docker_log=None,
        )
    )
    assert result["status"] == "preflight_blocked" and result["benchmark_score"] is None
    assert result["model_calls"] == 0 and result["custom_agent_adapter_implemented"] is False
