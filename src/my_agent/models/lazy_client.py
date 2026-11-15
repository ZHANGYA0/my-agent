"""Defer SDK loading and transport construction until the first client operation."""

from __future__ import annotations

from collections.abc import Callable
from threading import Lock
from typing import Any


class LazyClient:
    """Attribute proxy; publish a single client even when tools call from worker threads."""

    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._resolved: Any = None
        self._lock = Lock()

    def __getattr__(self, name: str) -> Any:
        with self._lock:
            if self._resolved is None:
                self._resolved = self._factory()
            client = self._resolved
        return getattr(client, name)
