from __future__ import annotations

import re
from pathlib import Path


def test_source_and_documentation_do_not_contain_api_keys() -> None:
    root = Path(__file__).parents[2]
    suffixes = {".py", ".md", ".toml", ".example"}
    key_pattern = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")
    violations: list[str] = []

    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if any(part in {".venv", ".git", ".pytest_cache", ".ruff_cache"} for part in path.parts):
            continue
        if key_pattern.search(path.read_text(encoding="utf-8", errors="ignore")):
            violations.append(str(path.relative_to(root)))

    assert not violations, "Possible API keys found in: " + ", ".join(violations)
