from pathlib import Path
from types import SimpleNamespace

from scripts.run_terminal_bench import MINIMUM_FREE_BYTES, storage_guard_snapshot


def test_workspace_room_does_not_hide_full_docker_volume(monkeypatch, tmp_path):
    def usage(path):
        return SimpleNamespace(free=20 * 1024**3 if Path(path).name == "workspace" else 5 * 1024**3)

    monkeypatch.setattr("scripts.run_terminal_bench.shutil.disk_usage", usage)
    result = storage_guard_snapshot([tmp_path / "workspace", tmp_path / "docker-data"])
    assert result["passed"] is False
    assert [row["passed"] for row in result["checks"]] == [True, False]


def test_existing_boundary_is_preserved(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "scripts.run_terminal_bench.shutil.disk_usage",
        lambda path: SimpleNamespace(free=MINIMUM_FREE_BYTES),
    )
    assert storage_guard_snapshot([tmp_path])["passed"] is True


def test_missing_or_unreadable_storage_fails_closed(monkeypatch, tmp_path):
    def unavailable(path):
        raise OSError("fixture")

    monkeypatch.setattr("scripts.run_terminal_bench.shutil.disk_usage", unavailable)
    result = storage_guard_snapshot([tmp_path])
    assert result["passed"] is False
    assert result["checks"][0]["free_bytes"] is None


def test_identical_paths_are_checked_once(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "scripts.run_terminal_bench.shutil.disk_usage",
        lambda path: SimpleNamespace(free=MINIMUM_FREE_BYTES),
    )
    result = storage_guard_snapshot([tmp_path, tmp_path])
    assert len(result["checks"]) == 1
