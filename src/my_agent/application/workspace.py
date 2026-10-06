"""本地 Workspace 启动边界, 不依赖终端或数据库 adapter。"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


def workspace_binding_key(workspace: Path) -> str:
    """返回工作区根目录的稳定标识。

    共用事件库用它过滤会话。绝对路径只参与本机标识计算; 为便于本机会话列表展示,
    ``run.started`` 另存一份本地路径, 但路径不进入 Trace 或模型上下文。
    """

    normalized = os.path.normcase(str(workspace.expanduser().resolve()))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def resolve_workspace_root(requested: Path) -> Path:
    """返回规范目录, 拒绝文件和不存在目标。"""

    resolved = requested.expanduser().resolve(strict=True)
    if not resolved.is_dir():
        raise NotADirectoryError(f"Workspace is not a directory: {requested}")
    return resolved
