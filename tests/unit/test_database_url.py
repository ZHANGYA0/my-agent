from pathlib import Path

from my_agent.composition.database import (
    LEGACY_DATABASE_URL,
    ensure_database_parent,
    resolve_database_url,
    sqlite_file,
)
from my_agent.composition.user_config import system_database_url


def test_resolve_database_url_maps_legacy_default_to_system_store(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("my_agent.composition.user_config.system_home", lambda: tmp_path / "home")
    monkeypatch.setattr(
        "my_agent.composition.database.system_database_url",
        lambda: f"sqlite+aiosqlite:///{(tmp_path / 'home' / 'events.db').as_posix()}",
    )

    assert resolve_database_url(LEGACY_DATABASE_URL) == system_database_url()


def test_resolve_database_url_keeps_explicit_override(tmp_path: Path) -> None:
    custom = f"sqlite+aiosqlite:///{(tmp_path / 'custom.db').as_posix()}"
    assert resolve_database_url(custom) == custom


def test_ensure_database_parent_creates_sqlite_directory(tmp_path: Path) -> None:
    database = tmp_path / "nested" / "events.db"
    url = f"sqlite+aiosqlite:///{database.as_posix()}"

    ensure_database_parent(url)

    assert database.parent.is_dir()
    assert sqlite_file(url) == database
    assert sqlite_file("sqlite+aiosqlite:///:memory:") is None
    assert sqlite_file("postgresql+asyncpg://agent@localhost/my_agent") is None
