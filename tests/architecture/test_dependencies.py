from __future__ import annotations

import ast
from pathlib import Path


def test_vendor_frameworks_do_not_leak_into_core() -> None:
    source_root = Path(__file__).parents[2] / "src" / "my_agent"
    core_directories = [
        "application",
        "context",
        "domain",
        "memory",
        "policy",
        "runtime",
        "sandbox",
        "tools",
    ]
    forbidden = {"agents", "anthropic", "fastapi", "openai", "opentelemetry", "sqlalchemy"}
    violations: list[str] = []

    for directory in core_directories:
        for path in (source_root / directory).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                imported: str | None = None
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split(".")[0] in forbidden:
                            violations.append(f"{path}:{node.lineno} imports {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported = node.module
                if imported and imported.split(".")[0] in forbidden:
                    violations.append(f"{path}:{node.lineno} imports {imported}")

    assert not violations, "Framework leakage into core:\n" + "\n".join(violations)
