"""严格限制在 workspace 内的 UTF-8 文本文件工具."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from my_agent.domain.models import (
    RiskLevel,
    ToolIdempotency,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.protocol import ToolExecutionContext


def resolve_workspace_path(workspace: Path, requested: str) -> Path:
    """解析路径并阻止 `..`、绝对路径等方式逃逸 workspace."""

    root = workspace.resolve()
    target = (root / requested).resolve()
    # 必须在 resolve 后判断, 否则 `folder/../../outside` 可以绕过字符串前缀检查.
    if not target.is_relative_to(root):
        raise PermissionError(f"Path escapes workspace: {requested}")
    return target


class ReadTextFileTool:
    """R0 只读文件工具."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="read_text_file",
            description="Read a UTF-8 text file inside the configured workspace.",
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={"type": "string"},
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read"],
            max_concurrency=8,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        return resolve_workspace_path(context.workspace, str(arguments["path"])).read_text(
            encoding="utf-8"
        )


class WriteTextFileTool:
    """R1 工作区写入工具, 是否自动批准由 PolicyEngine 决定."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="write_text_file",
            description="Write UTF-8 text to a file inside the configured workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "characters_written": {"type": "integer", "minimum": 0},
                },
                "required": ["path", "characters_written"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R1_WORKSPACE_WRITE,
            has_side_effects=True,
            supports_idempotency=True,
            side_effect_type=ToolSideEffect.WORKSPACE_WRITE,
            resource_scopes=["workspace:write"],
            idempotency=ToolIdempotency.INTRINSIC,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        target = resolve_workspace_path(context.workspace, str(arguments["path"]))
        # 只创建目标文件的父目录, 且目标已通过 workspace 边界校验.
        target.parent.mkdir(parents=True, exist_ok=True)
        content = str(arguments["content"])
        target.write_text(content, encoding="utf-8")
        return {"path": str(target), "characters_written": len(content)}
