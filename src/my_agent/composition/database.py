"""把 EventStore URL 解析到系统会话库。"""

from __future__ import annotations

from pathlib import Path

from my_agent.composition.user_config import system_database_url

LEGACY_DATABASE_URL = "sqlite+aiosqlite:///./my-agent.db"


def resolve_database_url(database_url: str) -> str:
    """把历史的工程相对默认库映射到系统会话库; 显式 URL 保持不变。"""

    if database_url == LEGACY_DATABASE_URL:
        return system_database_url()
    return database_url


def sqlite_file(database_url: str) -> Path | None:
    """从 SQLite URL 取出文件路径。内存库返回 None。"""

    if not database_url.startswith("sqlite"):
        return None
    marker = ":///"
    index = database_url.find(marker)
    if index < 0:
        return None
    raw = database_url[index + len(marker) :]
    if not raw or raw == ":memory:" or raw.startswith(":memory:"):
        return None
    return Path(raw)


def ensure_database_parent(database_url: str) -> None:
    """创建 SQLite 文件的父目录。PostgreSQL 等非文件 URL 不做处理。"""

    path = sqlite_file(database_url)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
