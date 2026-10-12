"""Normalize provider function-call arguments without guessing malformed JSON."""

from __future__ import annotations

import json
from typing import Any, cast

from my_agent.domain.models import INVALID_TOOL_ARGUMENTS_KEY


def decode_tool_arguments(raw: object) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            parsed: object = json.loads(raw)
        except json.JSONDecodeError:
            return {INVALID_TOOL_ARGUMENTS_KEY: raw[:1_024]}
    else:
        parsed = raw
    if isinstance(parsed, dict):
        return cast(dict[str, Any], parsed)
    return {INVALID_TOOL_ARGUMENTS_KEY: str(raw)[:1_024]}
