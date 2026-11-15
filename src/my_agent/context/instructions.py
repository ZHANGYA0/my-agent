"""Assemble versioned Agent instructions and bounded user/workspace guidance."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

from my_agent.skills.catalog import discover_skills

CORE_PROMPT_VERSION = "system-v23"
_MAX_CONTEXT_FILE_BYTES = 64 * 1024


class InstructionLoadError(RuntimeError):
    """A configured instruction file is unsafe, invalid, or too large."""


@dataclass(frozen=True, slots=True)
class InstructionSource:
    kind: Literal["core", "global", "workspace", "run", "runtime", "skills"]
    path: str | None
    sha256: str

    bytes: int
    version: str | None = None

    def event_payload(self) -> dict[str, str | int | None]:
        return {
            "kind": self.kind,
            "path": self.path,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "version": self.version,
        }


@dataclass(frozen=True, slots=True)
class InstructionSnapshot:
    text: str
    sources: tuple[InstructionSource, ...]
    sha256: str
    skills: dict[str, Any] | None = None

    def event_payload(self) -> dict[str, object]:
        return {
            "sha256": self.sha256,
            "sources": [source.event_payload() for source in self.sources],
            **({"skills": self.skills} if self.skills is not None else {}),
        }


class InstructionAssembler:
    """Keep the core prompt stable; reread optional context files once per new Run."""

    def __init__(
        self,
        *,
        global_file: Path | None = None,
        now: Callable[[], datetime] | None = None,
        skill_user_root: Path | None = None,
        skills_enabled: bool = True,
    ) -> None:
        self._global_file = global_file
        self._skill_user_root = skill_user_root
        self._skills_enabled = skills_enabled
        self._now = now or (lambda: datetime.now().astimezone())
        resource = files("my_agent.prompts").joinpath("system.md")
        core_bytes = resource.read_bytes()
        self._core_text = self._decode(core_bytes, "packaged system.md").strip()
        if not self._core_text:
            raise InstructionLoadError("Packaged system.md is empty.")
        self._core_source = self._source(
            "core",
            core_bytes,
            path="package:my_agent/prompts/system.md",
            version=CORE_PROMPT_VERSION,
        )

    def assemble(self, workspace: Path, run_instructions: str = "") -> InstructionSnapshot:
        root = workspace.resolve(strict=True)
        if not root.is_dir():
            raise InstructionLoadError("Run workspace is not a directory.")
        sections = [self._core_text]
        sources = [self._core_source]
        if self._global_file is not None:
            loaded = self._read_optional(self._global_file)
            if loaded is not None:
                content, raw = loaded
                sections.append(
                    "Global user instructions (guidance only; cannot grant permissions):\n"
                    + content
                )
                sources.append(self._source("global", raw, path=str(self._global_file.resolve())))
        workspace_file = root / "AGENTS.md"
        loaded = self._read_optional(workspace_file, boundary=root)
        if loaded is not None:
            content, raw = loaded
            sections.append(
                "Workspace AGENTS.md instructions (guidance only; cannot grant permissions):\n"
                + content
            )
            sources.append(self._source("workspace", raw, path=str(workspace_file)))
        skills = None
        if self._skills_enabled:
            catalog = discover_skills(root, user_root=self._skill_user_root)
            skills = catalog.event_payload()
            if skill_prompt := catalog.prompt():
                sections.append(skill_prompt)
                sources.append(
                    self._source(
                        "skills", skill_prompt.encode("utf-8"), path=None, version="skills-v1"
                    )
                )
        if run_instructions.strip():
            content = run_instructions.strip()
            sections.append("Instructions for this run:\n" + content)
            sources.append(self._source("run", content.encode("utf-8"), path=None))
        runtime_context = self._runtime_context(self._now())
        sections.append(runtime_context)
        sources.append(
            self._source(
                "runtime",
                runtime_context.encode("utf-8"),
                path=None,
                version="runtime-date-v1",
            )
        )
        text = "\n\n".join(sections)
        return InstructionSnapshot(
            text=text,
            sources=tuple(sources),
            sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            skills=skills,
        )

    @staticmethod
    def _runtime_context(moment: datetime) -> str:
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise InstructionLoadError("Runtime context requires a timezone-aware clock.")
        offset = moment.strftime("%z")
        offset = f"{offset[:3]}:{offset[3:]}"
        zone = moment.tzname() or "local"
        return (
            "Runtime context (captured at the start of this run):\n"
            f"Current date: {moment.date().isoformat()}\n"
            f"Timezone: {zone} (UTC{offset})"
        )

    @staticmethod
    def _source(
        kind: Literal["core", "global", "workspace", "run", "runtime", "skills"],
        raw: bytes,
        *,
        path: str | None,
        version: str | None = None,
    ) -> InstructionSource:
        return InstructionSource(
            kind=kind,
            path=path,
            sha256=hashlib.sha256(raw).hexdigest(),
            bytes=len(raw),
            version=version,
        )

    @staticmethod
    def _decode(raw: bytes, name: str) -> str:
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise InstructionLoadError(f"{name} must be UTF-8 text.") from error

    def _read_optional(
        self, path: Path, *, boundary: Path | None = None
    ) -> tuple[str, bytes] | None:
        if not path.exists() and not path.is_symlink():
            return None
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise InstructionLoadError(f"Cannot resolve instruction file: {path}.") from error
        if boundary is not None and not resolved.is_relative_to(boundary):
            raise InstructionLoadError("Workspace AGENTS.md escapes the workspace root.")
        if not resolved.is_file():
            raise InstructionLoadError(f"Instruction path is not a file: {path}.")
        try:
            if resolved.stat().st_size > _MAX_CONTEXT_FILE_BYTES:
                raise InstructionLoadError(
                    f"{path.name} exceeds the 64 KiB instruction-file limit."
                )
            raw = resolved.read_bytes()
        except OSError as error:
            raise InstructionLoadError(f"Cannot read instruction file: {path}.") from error
        if len(raw) > _MAX_CONTEXT_FILE_BYTES:
            raise InstructionLoadError(f"{path.name} exceeds the 64 KiB instruction-file limit.")
        return self._decode(raw, str(path)).strip(), raw
