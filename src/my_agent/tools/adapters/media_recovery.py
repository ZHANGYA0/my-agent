"""Bounded media recovery capabilities and safe, structured audit facts."""

from __future__ import annotations

import math
from typing import Any, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import JsonValue

from my_agent.tools.external_protocol import BrowserInteractionStep

RECOVERABLE_MEDIA_CODES = frozenset(
    {
        "MEDIA_SEEK_TIMEOUT",
        "MEDIA_METADATA_TIMEOUT",
        "MEDIA_POSITION_MISMATCH",
    }
)
MEDIA_RECOVERY_VERSION = "seek-recovery-1"
MEDIA_AUDIT_PREFIX = "MY_AGENT_MEDIA_AUDIT "


def target_initialization_url(url: str, steps: list[BrowserInteractionStep]) -> str | None:
    """Known start capability only. Never replay interactions or guess URL syntax."""
    seek = [step for step in steps if step.action == "seek"]
    if len(seek) != 1 or any(step.action not in {"wait", "seek", "screenshot"} for step in steps):
        return None
    seconds = seek[0].time_seconds
    if seconds is None:
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc not in {"www.youtube.com", "youtube.com"}:
        return None
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    identities = [value for key, value in pairs if key == "v"]
    if parsed.path != "/watch" or len(identities) != 1 or not identities[0]:
        return None
    if any(key not in {"v", "t", "list", "index", "feature", "si"} for key, _ in pairs):
        return None
    pairs = [(key, value) for key, value in pairs if key != "t"]
    pairs.append(("t", f"{seconds:.15g}s"))
    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlencode(pairs),
            parsed.fragment,
        )
    )


def safe_media_state(raw: object) -> dict[str, JsonValue]:
    """Only bounded numeric player facts; no page text, URLs, keys or request data."""
    if not isinstance(raw, dict):
        return {}
    data = cast(dict[str, Any], raw)
    state: dict[str, JsonValue] = {}
    for key in (
        "requested_seconds",
        "actual_seconds",
        "duration_seconds",
        "ready_state",
        "network_state",
        "media_error",
        "seekable_end",
        "frame_time_seconds",
        "frame_end_seconds",
        "paused",
        "seeking",
    ):
        value = data.get(key)
        if isinstance(value, bool):
            if key in {"paused", "seeking"}:
                state[key] = value
        elif isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= 86400:
            state[key] = value
    ranges: list[JsonValue] = []
    raw_ranges = data.get("buffered_ranges")
    if isinstance(raw_ranges, list):
        for raw_pair in cast(list[Any], raw_ranges)[:8]:
            if not isinstance(raw_pair, list):
                continue
            pair = cast(list[Any], raw_pair)
            if (
                len(pair) == 2
                and all(
                    isinstance(v, (int, float))
                    and not isinstance(v, bool)
                    and math.isfinite(v)
                    and 0 <= v <= 86400
                    for v in pair
                )
                and pair[0] <= pair[1]
            ):
                ranges.append([pair[0], pair[1]])
        state["buffered_ranges"] = ranges
    return state
