"""Explicit local I/O capture. Never add bodies to the general attribute allowlist."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, Literal, cast

from pydantic import BaseModel

from my_agent.observability.api_capture import SecretFilter

Direction = Literal["input", "output"]
_PRIVATE = re.compile(
    r"(?:^|[-_])(?:authorization|proxy[-_]?authorization|cookie|set[-_]?cookie|"
    r"api[-_]?key|access[-_]?key(?:[-_]?id)?|private[-_]?key|token|"
    r"secret|password|passwd|credentials?|accessToken|refreshToken|clientSecret)$",
    re.I,
)
_BEARER = re.compile(r"(?i)\b(Bearer|Basic)\s+[a-z0-9._~+/=-]{6,}")
_KEY = re.compile(r"\b(?:sk-(?:proj-)?[a-zA-Z0-9_-]{16,}|gh[pousr]_[a-zA-Z0-9]{20,})\b")
_WIRE_SECRET = re.compile(
    r'(?i)("(?:[\w-]*[-_])?(?:token|secret|private[-_]?key|passwd|password|credentials?|'
    r'api[-_]?key|clientSecret|accessToken|refreshToken|authorization|cookie)"\s*:\s*)'
    r'"(?:[^"\\]|\\.)*"'
)
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:[\w-]*[-_])?(?:key|apiKey|token|secret|password|signature)=)"
    r"(?!\.\.\.(?!\.))[^&\s#\"<>\\']+"
)
_ASSIGNMENT = re.compile(
    r"""(?i)(\b(?:[\w-]*api[_-]?key|[\w-]*token|password|passwd|[\w-]*secret|"""
    r"""authorization|cookie)["']?\s*[:=]\s*)(?:"(?:[^"\\]|\\.)*"|'[^']*'|[^\s,;&}]+)"""
)


class ContentEncoder:
    """Encode an isolated copy of a complete logical call, including nested JSON strings."""

    def __init__(self, secrets: Sequence[str]) -> None:
        self._filter = SecretFilter(secrets)

    def _text(self, text: str) -> str:
        text = self._filter.clean(text.encode()).decode()
        text = _KEY.sub("[REDACTED]", text)
        text = _BEARER.sub(r"\1 [REDACTED]", text)
        text = _QUERY_SECRET.sub(r"\1[REDACTED]", text)
        return _ASSIGNMENT.sub(r"\1[REDACTED]", text)

    def wire(self, data: bytes) -> bytes:
        """Preserve JSON spacing and SSE boundaries when masking transport data."""
        data = self._filter.clean(data)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return data
        text = _KEY.sub("[REDACTED]", text)
        text = _BEARER.sub(r"\1 [REDACTED]", text)
        text = _QUERY_SECRET.sub(r"\1[REDACTED]", text)
        return _WIRE_SECRET.sub(r'\1"[REDACTED]"', text).encode("utf-8")

    def headers(self, headers: dict[str, str]) -> str:
        return json.dumps(
            {k: self._text(v) for k, v in self._filter.headers(headers).items()},
            ensure_ascii=False,
        )

    def _clean(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                self._text(k): "[REDACTED]" if _PRIVATE.search(k) else self._clean(v)
                for k, v in cast(dict[str, Any], value).items()
            }
        if isinstance(value, list):
            return [self._clean(v) for v in cast(list[Any], value)]
        if isinstance(value, str):
            return self._text(value)
        return value

    def encode(self, direction: Direction, value: object) -> dict[str, str]:
        if isinstance(value, BaseModel):
            value = value.model_dump(mode="json", exclude_none=True)
        if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            try:
                value = json.loads(value)
            except (ValueError, RecursionError):
                pass
        plain = isinstance(value, str)
        safe = self._clean(value)
        body = (
            safe
            if plain
            else json.dumps(safe, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        )
        return {
            f"{direction}.value": body,
            f"{direction}.mime_type": "text/plain" if plain else "application/json",
        }
