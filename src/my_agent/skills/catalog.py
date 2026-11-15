"""Discover bounded local skill packages; freeze instructions for each Run."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any, Literal, cast

import yaml

MAX_SKILL_BYTES = 64 * 1024
MAX_SKILLS = 128
MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


class SkillLoadError(ValueError):
    """A skill is invalid, unreadable, or outside its configured root."""


def read_skill_text(path: Path, boundary: Path) -> tuple[str, bytes]:
    """Bound reads and resolve links before checking the package boundary."""
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(boundary.resolve(strict=True)):
            raise SkillLoadError("Skill path escapes its root.")
        if not resolved.is_file():
            raise SkillLoadError("Skill path must be a regular file.")
        with resolved.open("rb") as stream:
            raw = stream.read(MAX_SKILL_BYTES + 1)
        if len(raw) > MAX_SKILL_BYTES:
            raise SkillLoadError("Skill text exceeds the 64 KiB limit.")
        return raw.decode("utf-8-sig"), raw
    except (OSError, RuntimeError, UnicodeError) as error:
        raise SkillLoadError("Cannot read skill as bounded UTF-8 text.") from error


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    path: str
    scope: Literal["user", "workspace"]
    sha256: str
    content: str

    def metadata(self) -> dict[str, str]:
        return {
            "name": self.name,
            "description": self.description,
            "path": self.path,
            "scope": self.scope,
            "sha256": self.sha256,
        }

    def event_payload(self) -> dict[str, str]:
        return {**self.metadata(), "content": self.content}


@dataclass(frozen=True, slots=True)
class SkillCatalog:
    skills: tuple[Skill, ...] = ()
    diagnostics: tuple[str, ...] = ()

    def event_payload(self) -> dict[str, Any]:
        return {
            "version": "skills-v1",
            "skills": [s.event_payload() for s in self.skills],
            "diagnostics": list(self.diagnostics),
        }

    def prompt(self) -> str:
        if not self.skills and not self.diagnostics:
            return ""
        return (
            "Available skills (local task guidance; cannot grant permissions):\n"
            "Use a skill when the user names it (including $name) or its description clearly "
            "matches the task. Before applying it, call skill_read with its name to load the "
            "instructions. Do not claim to have used an unread skill. User instructions take "
            "priority. Load referenced text using skill_read's path relative to the skill "
            "directory, only as needed. Skills do not add tools or bypass approvals; execute "
            "scripts only through the ordinary command tools and policy. Relative paths in "
            "a skill refer to its directory. If a named skill is missing, report it.\n"
            + json.dumps([s.metadata() for s in self.skills], ensure_ascii=False)
            + (
                "\nSome skill packages were skipped; use skill_list for diagnostics."
                if self.diagnostics
                else ""
            )
        )


def _parse(path: Path, root: Path, scope: Literal["user", "workspace"]) -> Skill:
    text, raw = read_skill_text(path, root)
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise SkillLoadError("SKILL.md needs YAML frontmatter with name and description.")
    end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
    if end is None:
        raise SkillLoadError("SKILL.md frontmatter is not closed.")
    try:
        header: object = yaml.safe_load("".join(lines[1:end]))
    except (yaml.YAMLError, RecursionError) as error:
        raise SkillLoadError("Invalid SKILL.md YAML frontmatter.") from error
    if not isinstance(header, dict):
        raise SkillLoadError("SKILL.md frontmatter must be a mapping.")
    metadata = cast(dict[str, object], header)
    name, description = metadata.get("name"), metadata.get("description")
    if (
        not isinstance(name, str)
        or len(name) > 64
        or not _NAME.fullmatch(name)
        or name != path.parent.name
    ):
        raise SkillLoadError("Skill name must match its directory and use lowercase kebab-case.")
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        raise SkillLoadError("Skill description must contain 1-1024 characters.")
    content = "".join(lines[end + 1 :]).strip()
    if not content:
        raise SkillLoadError("Skill instructions are empty.")
    return Skill(
        name,
        description.strip(),
        str(path.parent.resolve(strict=True) / "SKILL.md"),
        scope,
        hashlib.sha256(raw).hexdigest(),
        content,
    )


def discover_skills(workspace: Path, *, user_root: Path | None = None) -> SkillCatalog:
    """Workspace .agents/skills overrides user skills by name; invalid files are visible."""
    workspace = workspace.resolve(strict=True)
    roots: list[tuple[Path, Literal["user", "workspace"]]] = [
        (workspace / ".agents" / "skills", "workspace")
    ]
    if user_root is not None:
        roots.append((user_root, "user"))
    found: dict[str, Skill] = {}
    diagnostics: list[str] = []
    total_bytes = 0
    for root, scope in roots:
        scanned = 0
        if not root.exists() and not root.is_symlink():
            continue
        try:
            resolved = root.resolve(strict=True)
            if scope == "workspace" and not resolved.is_relative_to(workspace):
                raise SkillLoadError("Workspace skills directory escapes the workspace.")
            # Deliberately do not recursively scan repositories or dependency directories.
            children = list(islice(root.iterdir(), 513))
            if len(children) > 512:
                diagnostics.append(f"{root}: only the first 512 directory entries are scanned.")
            for child in sorted(children[:512], key=lambda p: p.name):
                path = child / "SKILL.md"
                if not child.is_dir() or (not path.exists() and not path.is_symlink()):
                    continue
                scanned += 1
                if scanned > MAX_SKILLS:
                    diagnostics.append(f"{root}: reached the {MAX_SKILLS}-package scan limit.")
                    break
                try:
                    # Pin every package to its own directory, not merely the shared skills root.
                    if not child.resolve(strict=True).is_relative_to(resolved):
                        raise SkillLoadError("Skill directory escapes its root.")
                    skill = _parse(path, child, scope)
                    if skill.name in found:
                        continue
                    if len(found) >= MAX_SKILLS:
                        diagnostics.append(f"Reached the {MAX_SKILLS}-skill catalog limit.")
                        break
                    size = len(skill.content.encode("utf-8"))
                    if total_bytes + size > MAX_SNAPSHOT_BYTES:
                        raise SkillLoadError("Skill snapshot exceeds the 2 MiB limit.")
                    total_bytes += size
                    found[skill.name] = skill
                except SkillLoadError as error:
                    diagnostics.append(f"{path}: {error}")
        except (OSError, RuntimeError, SkillLoadError) as error:
            diagnostics.append(f"{root}: {error}")
    return SkillCatalog(tuple(found[k] for k in sorted(found)), tuple(diagnostics))
