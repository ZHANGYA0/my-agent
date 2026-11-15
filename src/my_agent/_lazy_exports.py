"""Resolve public package exports without importing unrelated implementations."""

from __future__ import annotations

from importlib import import_module
from typing import Any


def resolve_export(
    package: str,
    name: str,
    exports: dict[str, str],
    namespace: dict[str, Any],
) -> Any:
    module = exports.get(name)
    if module is None:
        raise AttributeError(f"module {package!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    namespace[name] = value
    return value
