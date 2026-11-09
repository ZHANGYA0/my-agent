"""用户级配置和会话库位置, 不随工作区变化。"""

from __future__ import annotations

from pathlib import Path


def system_home() -> Path:
    """返回所有工作区共用的用户目录。"""

    return Path.home() / ".my-agent"


def settings_file() -> Path:
    """返回系统配置文件。文件不存在时使用内置默认值。"""

    return system_home() / "settings.json"


def models_file() -> Path:
    """返回用户级接口和模型目录, 所有工作区共用。"""

    return system_home() / "models.json"


def system_database_url() -> str:
    """返回共用会话事件库的 SQLite URL。"""

    database = (system_home() / "events.db").as_posix()
    return f"sqlite+aiosqlite:///{database}"
