from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

_SOURCE_DIRS = (
    ".github",
    ".vscode",
    "baselines",
    "docs",
    "scripts",
    "src",
    "tests",
    "web",
)
_ROOT_FILES = (".env.example", "AGENTS.md", "CONTRIBUTING.md", "README.md", "pyproject.toml")
_SCANNED_SUFFIXES = {".py", ".md", ".toml", ".example"}


def _project_files(root: Path) -> Iterator[Path]:
    """Scan maintained project paths, including newly created untracked files."""

    for name in _ROOT_FILES:
        path = root / name
        if path.is_file():
            yield path
    for name in _SOURCE_DIRS:
        for path in (root / name).rglob("*"):
            if path.is_file() and path.suffix in _SCANNED_SUFFIXES:
                yield path


def test_source_and_documentation_do_not_contain_api_keys() -> None:
    root = Path(__file__).parents[2]
    key_pattern = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")
    violations: list[str] = []

    for path in _project_files(root):
        if key_pattern.search(path.read_text(encoding="utf-8", errors="ignore")):
            violations.append(str(path.relative_to(root)))

    assert not violations, "Possible API keys found in: " + ", ".join(violations)


def test_secret_scan_includes_new_project_files_but_excludes_external_references(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "new_file.py").write_text("new code", encoding="utf-8")
    (tmp_path / "README.md").write_text("project docs", encoding="utf-8")
    (tmp_path / "hermes-audit-current").mkdir()
    (tmp_path / "hermes-audit-current" / "reference.md").write_text(
        "external reference", encoding="utf-8"
    )

    scanned = {path.relative_to(tmp_path).as_posix() for path in _project_files(tmp_path)}

    assert scanned == {"README.md", "src/new_file.py"}
