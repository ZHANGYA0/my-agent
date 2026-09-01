"""应用启动时执行正式 Alembic 迁移."""

from __future__ import annotations

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config


async def upgrade_database(database_url: str) -> None:
    """在线程中运行 Alembic, 避免嵌套当前异步事件循环."""

    await asyncio.to_thread(_upgrade_sync, database_url)


def _upgrade_sync(database_url: str) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(config, "head")
