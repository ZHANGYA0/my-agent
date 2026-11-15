"""Read frozen skill instructions and bounded text resources without executing code."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.skills.catalog import SkillLoadError, read_skill_text
from my_agent.tools.builtin.files import is_sensitive_workspace_path
from my_agent.tools.failures import PublicToolValueError, ToolFailureCode
from my_agent.tools.protocol import ToolExecutionContext


class ListSkillsTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="skill_list",
            description="List this run's available skills and skipped-package diagnostics.",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            risk_level=RiskLevel.R0_READ_ONLY,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        del arguments
        return {
            "skills": [
                {k: v for k, v in skill.items() if k != "content"}
                for skill in context.skill_snapshot.get("skills", [])
            ],
            "diagnostics": context.skill_snapshot.get("diagnostics", []),
        }


class ReadSkillTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="skill_read",
            description=(
                "Read a skill's instructions from this run's snapshot. Optional path "
                "reads a UTF-8 reference or script relative to that skill's directory; "
                "scripts are returned as text and never executed."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "minLength": 1},
                    "path": {"type": "string", "minLength": 1},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["skills:read"],
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(self._read, arguments, context)
        except (SkillLoadError, OSError, RuntimeError) as error:
            if isinstance(error, PublicToolValueError):
                raise
            raise PublicToolValueError(ToolFailureCode.SKILL_RESOURCE_REJECTED) from error

    @staticmethod
    def _read(arguments: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        name = str(arguments["name"])
        skill = next(
            (s for s in context.skill_snapshot.get("skills", []) if s["name"] == name), None
        )
        if skill is None:
            raise PublicToolValueError(ToolFailureCode.SKILL_UNAVAILABLE)
        requested = str(arguments.get("path", "SKILL.md"))
        # Check both path syntaxes, even when the host OS is different.
        posix = PurePosixPath(requested.replace("\\", "/"))
        windows = PureWindowsPath(requested)
        if posix.is_absolute() or windows.drive or windows.root or ".." in posix.parts:
            raise SkillLoadError("Skill resource path must be relative without '..'.")
        if posix.as_posix() == "SKILL.md":
            return {**skill, "snapshot": True}
        root = Path(skill["path"]).parent
        target = root.joinpath(*posix.parts)
        # Reject sensitive names along both the lexical and resolved path.
        resolved_root, resolved_target = root.resolve(), target.resolve()
        if not resolved_target.is_relative_to(resolved_root):
            raise SkillLoadError("Skill resource path escapes its directory.")
        if is_sensitive_workspace_path(root, target) or is_sensitive_workspace_path(
            resolved_root, resolved_target
        ):
            raise SkillLoadError("Sensitive files cannot be read as skill resources.")
        # Prevent replacing a package directory with a link after Run creation.
        if resolved_root != root:
            raise SkillLoadError("Skill directory changed since the run started.")
        if resolved_target == (root / "SKILL.md").resolve():
            return {**skill, "snapshot": True}
        content, raw = read_skill_text(target, root)
        return {
            "name": name,
            "path": str(target),
            "content": content,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "snapshot": False,
        }
